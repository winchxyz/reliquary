"""secp256k1 for checking a buyer's signatures and signing Nostr events: BIP 340 Schnorr (sign, verify) and ECDSA
(verify only). Pure Python after BIP 340's reference code; slow, and used only a few times per command.

Nothing here touches a lock: PQSB signs locks. The only secret this module sees is reliq's Nostr key.
"""
import hashlib
import secrets

P = 2 ** 256 - 2 ** 32 - 977
N = 0xFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFEBAAEDCE6AF48A03BBFD25E8CD0364141
G = (0x79BE667EF9DCBBAC55A06295CE870B07029BFCDB2DCE28D959F2815B16F81798,
     0x483ADA7726A3C4655DA4FBFC0E1108A8FD17B448A68554199C47D08FFB10D4B8)


def _add(a, b):
    if a is None: return b
    if b is None: return a
    if a[0] == b[0] and (a[1] + b[1]) % P == 0: return None
    if a == b:
        lam = 3 * a[0] * a[0] * pow(2 * a[1], P - 2, P) % P
    else:
        lam = (b[1] - a[1]) * pow(b[0] - a[0], P - 2, P) % P
    x = (lam * lam - a[0] - b[0]) % P
    return x, (lam * (a[0] - x) - a[1]) % P


def _mul(pt, k):
    r = None
    for i in range(256):
        if (k >> i) & 1: r = _add(r, pt)
        pt = _add(pt, pt)
    return r


def _lift_x(x):
    if x >= P: return None
    y2 = (pow(x, 3, P) + 7) % P
    y = pow(y2, (P + 1) // 4, P)
    if y * y % P != y2: return None
    return x, y if y % 2 == 0 else P - y


def _tagged(tag, msg):
    t = hashlib.sha256(tag.encode()).digest()
    return hashlib.sha256(t + t + msg).digest()


def _int(b):
    return int.from_bytes(b, "big")


def _b32(x):
    return x.to_bytes(32, "big")


# ---------------------------------------------------------------- BIP 340
def xonly_pub(seckey):
    d = _int(seckey)
    if not 0 < d < N: raise ValueError("bad secret key")
    return _b32(_mul(G, d)[0])


def schnorr_sign(msg32, seckey, aux=None):
    d0 = _int(seckey)
    if not 0 < d0 < N: raise ValueError("bad secret key")
    pt = _mul(G, d0)
    d = d0 if pt[1] % 2 == 0 else N - d0
    t = _b32(d ^ _int(_tagged("BIP0340/aux", aux or secrets.token_bytes(32))))
    k0 = _int(_tagged("BIP0340/nonce", t + _b32(pt[0]) + msg32)) % N
    if k0 == 0: raise ValueError("nonce is zero")
    r = _mul(G, k0)
    k = k0 if r[1] % 2 == 0 else N - k0
    e = _int(_tagged("BIP0340/challenge", _b32(r[0]) + _b32(pt[0]) + msg32)) % N
    sig = _b32(r[0]) + _b32((k + e * d) % N)
    if not schnorr_verify(msg32, _b32(pt[0]), sig): raise ValueError("signature does not verify")
    return sig


def schnorr_verify(msg32, pub32, sig):
    if len(pub32) != 32 or len(sig) != 64: return False
    pt = _lift_x(_int(pub32))
    r, s = _int(sig[:32]), _int(sig[32:])
    if pt is None or r >= P or s >= N: return False
    e = _int(_tagged("BIP0340/challenge", sig[:32] + pub32 + msg32)) % N
    R = _add(_mul(G, s), _mul(pt, N - e))
    return R is not None and R[1] % 2 == 0 and R[0] == r


def taproot_tweak_pub(internal32, merkle_root=b""):
    """The output key of a key-path-only taproot output (BIP 86 when merkle_root is empty)."""
    pt = _lift_x(_int(internal32))
    if pt is None: raise ValueError("bad internal key")
    t = _int(_tagged("TapTweak", internal32 + merkle_root))
    if t >= N: raise ValueError("bad tweak")
    return _b32(_add(pt, _mul(G, t))[0])


# ---------------------------------------------------------------- ECDSA (verify only)
def _decompress(pub):
    if len(pub) != 33 or pub[0] not in (2, 3): return None
    pt = _lift_x(_int(pub[1:]))
    if pt is None: return None
    return pt if pt[1] % 2 == pub[0] % 2 else (pt[0], P - pt[1])


def parse_der(sig):
    """(r, s) from a strict DER signature without its sighash byte, or None."""
    try:
        if len(sig) < 8 or sig[0] != 0x30 or sig[1] != len(sig) - 2: return None
        if sig[2] != 2: return None
        lr = sig[3]
        r = sig[4:4 + lr]
        if sig[4 + lr] != 2: return None
        ls = sig[5 + lr]
        s = sig[6 + lr:6 + lr + ls]
        if 6 + lr + ls != len(sig) or not r or not s: return None
        if r[0] & 0x80 or s[0] & 0x80: return None
        if (len(r) > 1 and r[0] == 0 and not r[1] & 0x80) or (len(s) > 1 and s[0] == 0 and not s[1] & 0x80): return None
        return _int(r), _int(s)
    except IndexError:
        return None


def ecdsa_verify(msg32, pub33, der):
    """True for a valid low-s ECDSA signature (DER, without the sighash byte) of msg32 by a compressed key."""
    rs, pt = parse_der(der), _decompress(pub33)
    if not rs or not pt: return False
    r, s = rs
    if not (0 < r < N and 0 < s <= N // 2): return False
    w = pow(s, N - 2, N)
    R = _add(_mul(G, _int(msg32) * w % N), _mul(pt, r * w % N))
    return R is not None and R[0] % N == r
