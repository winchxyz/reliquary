"""A whole transaction, witnesses included, and the signature hashes a deal's buyer signs with.

tx.py reads transactions for their outputs; a deal needs more: every input's sequence and witness, to check the
buyer's signatures before the lock is used up on the deal, and to compare the signed deal with the offer.
"""
import hashlib
import struct

from . import secp

SIGHASH_ALL, SIGHASH_NONE, SIGHASH_SINGLE, ANYONECANPAY = 1, 2, 3, 0x80


class RawTxError(ValueError):
    pass


def sha256(b):
    return hashlib.sha256(b).digest()


def dsha(b):
    return sha256(sha256(b))


def hash160(b):
    return hashlib.new("ripemd160", sha256(b)).digest()


def varint(n):
    if n < 0xFD: return bytes([n])
    if n <= 0xFFFF: return b"\xfd" + struct.pack("<H", n)
    if n <= 0xFFFFFFFF: return b"\xfe" + struct.pack("<I", n)
    return b"\xff" + struct.pack("<Q", n)


def ser_bytes(b):
    return varint(len(b)) + b


class TxIn:
    def __init__(self, txid, vout, script_sig=b"", sequence=0xFFFFFFFF, witness=None):
        self.txid, self.vout, self.script_sig, self.sequence = txid, vout, script_sig, sequence
        self.witness = list(witness or [])

    def outpoint(self):
        return bytes.fromhex(self.txid)[::-1] + struct.pack("<I", self.vout)

    def __eq__(self, o):
        return vars(self) == vars(o)


class Tx:
    def __init__(self, version=2, inputs=None, outputs=None, locktime=0):
        self.version, self.locktime = version, locktime
        self.inputs = list(inputs or [])
        self.outputs = list(outputs or [])          # [(sats, script bytes)]

    @classmethod
    def from_hex(cls, raw_hex):
        try:
            b = bytes.fromhex(raw_hex.strip())
        except ValueError:
            raise RawTxError("not hex") from None
        i = 0

        def take(n):
            nonlocal i
            if i + n > len(b): raise RawTxError("transaction ends early")
            out = b[i:i + n]; i += n
            return out

        def vi():
            n = take(1)[0]
            return n if n < 0xFD else int.from_bytes(take({0xFD: 2, 0xFE: 4, 0xFF: 8}[n]), "little")

        t = cls(struct.unpack("<i", take(4))[0])
        seg = b[i:i + 2] == b"\x00\x01"
        if seg: take(2)
        for _ in range(vi()):
            txid = take(32)[::-1].hex(); vout = struct.unpack("<I", take(4))[0]
            ss = take(vi()); seq = struct.unpack("<I", take(4))[0]
            t.inputs.append(TxIn(txid, vout, ss, seq))
        for _ in range(vi()):
            v = struct.unpack("<q", take(8))[0]
            t.outputs.append((v, take(vi())))
        if seg:
            for x in t.inputs:
                x.witness = [take(vi()) for _ in range(vi())]
        t.locktime = struct.unpack("<I", take(4))[0]
        if i != len(b): raise RawTxError("trailing bytes after the transaction")
        if not t.inputs or not t.outputs: raise RawTxError("a transaction needs inputs and outputs")
        return t

    def outputs_bytes(self, outs=None):
        return b"".join(struct.pack("<q", v) + ser_bytes(s) for v, s in (self.outputs if outs is None else outs))

    def serialize(self, witness=True):
        seg = witness and any(x.witness for x in self.inputs)
        b = struct.pack("<i", self.version) + (b"\x00\x01" if seg else b"") + varint(len(self.inputs))
        for x in self.inputs:
            b += x.outpoint() + ser_bytes(x.script_sig) + struct.pack("<I", x.sequence)
        b += varint(len(self.outputs)) + self.outputs_bytes()
        if seg:
            for x in self.inputs:
                b += varint(len(x.witness)) + b"".join(ser_bytes(w) for w in x.witness)
        return b + struct.pack("<I", self.locktime)

    def hex(self):
        return self.serialize().hex()

    def txid(self):
        return dsha(self.serialize(witness=False))[::-1].hex()

    def vsize(self):
        base = len(self.serialize(witness=False))
        total = len(self.serialize())
        return -(-(base * 3 + total) // 4)

    # ---- BIP 143 (segwit v0)
    def sighash_v0(self, index, script_code, amount, hashtype):
        base, acp = hashtype & 0x1F, hashtype & ANYONECANPAY
        zero = b"\0" * 32
        prevouts = dsha(b"".join(x.outpoint() for x in self.inputs)) if not acp else zero
        seqs = (dsha(b"".join(struct.pack("<I", x.sequence) for x in self.inputs))
                if not acp and base not in (SIGHASH_SINGLE, SIGHASH_NONE) else zero)
        if base not in (SIGHASH_SINGLE, SIGHASH_NONE):
            outs = dsha(self.outputs_bytes())
        elif base == SIGHASH_SINGLE and index < len(self.outputs):
            outs = dsha(self.outputs_bytes([self.outputs[index]]))
        else:
            outs = zero
        i = self.inputs[index]
        pre = (struct.pack("<i", self.version) + prevouts + seqs + i.outpoint() + ser_bytes(script_code)
               + struct.pack("<qI", amount, i.sequence) + outs + struct.pack("<II", self.locktime, hashtype))
        return dsha(pre)

    # ---- BIP 341 (taproot key path, no annex)
    def sighash_taproot(self, index, prevouts, hashtype):
        """prevouts: [(sats, scriptPubKey)] of every input, in order."""
        base, acp = hashtype & 0x03, hashtype & ANYONECANPAY
        if hashtype not in (0x00, 0x01, 0x02, 0x03, 0x81, 0x82, 0x83): raise RawTxError("bad taproot sighash type")
        if base == SIGHASH_SINGLE and index >= len(self.outputs): raise RawTxError("SIGHASH_SINGLE with no output")
        m = bytes([0x00, hashtype]) + struct.pack("<iI", self.version, self.locktime)
        if not acp:
            m += sha256(b"".join(x.outpoint() for x in self.inputs))
            m += sha256(b"".join(struct.pack("<q", v) for v, _ in prevouts))
            m += sha256(b"".join(ser_bytes(s) for _, s in prevouts))
            m += sha256(b"".join(struct.pack("<I", x.sequence) for x in self.inputs))
        if base not in (SIGHASH_NONE, SIGHASH_SINGLE):
            m += sha256(self.outputs_bytes())
        m += bytes([0])                                       # spend type: key path, no annex
        if acp:
            x = self.inputs[index]
            m += x.outpoint() + struct.pack("<q", prevouts[index][0]) + ser_bytes(prevouts[index][1]) \
                + struct.pack("<I", x.sequence)
        else:
            m += struct.pack("<I", index)
        if base == SIGHASH_SINGLE:
            m += sha256(self.outputs_bytes([self.outputs[index]]))
        return secp._tagged("TapSighash", m)


def p2wpkh_code(pkh):
    return b"\x76\xa9\x14" + pkh + b"\x88\xac"


def check_input_signature(tx, index, prevouts, hashtype):
    """True if input `index` carries a valid signature of type `hashtype` for its prevout. Takes P2TR key path,
    P2WPKH and P2SH-P2WPKH; anything else is refused (returns a reason). Returns (ok, reason)."""
    x = tx.inputs[index]
    amount, spk = prevouts[index]
    if len(spk) == 34 and spk[:2] == b"\x51\x20":                       # P2TR
        if x.script_sig: return False, "a taproot input with a scriptSig"
        if len(x.witness) != 1: return False, "not a key-path taproot spend"
        sig = x.witness[0]
        if len(sig) != 65 or sig[64] != hashtype: return False, f"not signed with sighash type {hashtype:#x}"
        msg = tx.sighash_taproot(index, prevouts, hashtype)
        return (True, "") if secp.schnorr_verify(msg, spk[2:], sig[:64]) else (False, "bad taproot signature")
    if len(spk) == 22 and spk[:2] == b"\x00\x14":                       # P2WPKH
        pkh, nested = spk[2:], False
        if x.script_sig: return False, "a P2WPKH input with a scriptSig"
    elif len(spk) == 23 and spk[:2] == b"\xa9\x14" and spk[22] == 0x87:  # P2SH-P2WPKH
        redeem = x.script_sig[1:] if x.script_sig[:1] == b"\x16" else b""
        if len(x.script_sig) != 23 or len(redeem) != 22 or redeem[:2] != b"\x00\x14" or hash160(redeem) != spk[2:22]:
            return False, "not a P2SH-P2WPKH spend"
        pkh, nested = redeem[2:], True
    else:
        return False, "an input type the market does not take (P2TR, P2WPKH or P2SH-P2WPKH only)"
    if len(x.witness) != 2: return False, "not a P2WPKH witness"
    sig, pub = x.witness
    if not sig or sig[-1] != hashtype: return False, f"not signed with sighash type {hashtype:#x}"
    if len(pub) != 33 or hash160(pub) != pkh: return False, "the witness key is not the output's"
    msg = tx.sighash_v0(index, p2wpkh_code(pkh), amount, hashtype)
    ok = secp.ecdsa_verify(msg, pub, sig[:-1])
    return (True, "") if ok else (False, "bad" + (" P2SH-" if nested else " ") + "P2WPKH signature")
