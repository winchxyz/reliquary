"""Alkanes on the regtest stand: mint DIESEL (alkane 2:0) and move whole outputs, with bitcoin-cli and the ord wallet.

The stand runs metashrew (rockshrew-mono) with the alkanes wasm built with --features regtest, from block 0, and
names it in config.json as alkanes_url. reliq has no protostone code (it only moves whole outputs); these helpers are
for tests.

Protostone encoding (alkanes-rs protorune, oyl-sdk ProtoStone.encipher), for the one message we send:
  calldata  = LEB128 of the cellpack [2, 0, 77] (DIESEL's mint opcode)
  protostone = [protocol tag 1, length, POINTER 91, 0, REFUND 93, 0, MESSAGE 81, *u128 chunks of calldata]
  runestone  = OP_RETURN OP_13 <push: for each u128 chunk of LEB128(protostone): varint(16383) varint(chunk)>
A u128 chunk is up to 15 bytes, little-endian.
"""
import time
from decimal import Decimal

from reliq.alkanes import Alkanes
from reliq.btc import Node

PROTOCOL_FIELD = 16383
POINTER, REFUND, MESSAGE = 91, 93, 81
DIESEL = "2:0"


def leb128(values):
    out = bytearray()
    for n in values:
        while True:
            b = n & 0x7F
            n >>= 7
            out.append(b | (0x80 if n else 0))
            if not n:
                break
    return bytes(out)


def chunks(data):
    """15-byte little-endian u128s."""
    return [int.from_bytes(data[i:i + 15], "little") for i in range(0, len(data), 15)]


def protostone_script(cellpack, pointer=0, refund=0):
    msg = chunks(leb128(cellpack))
    body = [POINTER, pointer, REFUND, refund, MESSAGE, *msg]
    stone = [1, len(body), *body]
    payload = bytearray()
    for v in chunks(leb128(stone)):
        payload += leb128([PROTOCOL_FIELD, v])
    assert len(payload) <= 75
    return bytes([0x6A, 0x5D, len(payload)]) + bytes(payload)


def _varint(n):
    if n < 0xFD:
        return bytes([n])
    return b"\xfd" + n.to_bytes(2, "little")


class AlkanesStand:
    def __init__(self, cfg, wallet="ord"):
        c = dict(cfg)
        c["bitcoin_cli_args"] = [*cfg["bitcoin_cli_args"], f"-rpcwallet={wallet}"]
        self.w = Node(c)
        self.cfg = cfg

    def _sign_send(self, raw):
        signed = self.w.call("signrawtransactionwithwallet", raw)
        if not signed.get("complete"):
            raise RuntimeError(f"could not sign: {signed.get('errors')}")
        return self.w.call("sendrawtransaction", signed["hex"])

    def mint_diesel(self, to_address, fee_rate=2):
        """One DIESEL mint: output 0 (546 sat to `to_address`) gets the minted DIESEL. Returns the txid."""
        placeholder = "6a0100"
        raw = self.w.call("createrawtransaction", [], [{to_address: "0.00000546"}, {"data": "00"}])
        script = protostone_script([2, 0, 77])
        old = "0000000000000000" + "03" + placeholder
        assert raw.count(old) == 1
        raw = raw.replace(old, "0000000000000000" + _varint(len(script)).hex() + script.hex())
        funded = self.w.call("fundrawtransaction", raw, {"fee_rate": fee_rate, "changePosition": 2,
                                                          "lockUnspents": True})
        return self._sign_send(funded["hex"])

    def send_outpoint(self, outpoint, to_address, value, fee_rate=2, extra=None):
        """Spend `outpoint` (and wallet coins for the fee) with no runestone: output 0 pays `to_address` `value`
        sat, so every alkane in the inputs settles there. `extra`: more {address: btc} outputs after it."""
        txid, vout = outpoint.split(":")
        outs = [{to_address: str(Decimal(value) / Decimal(100_000_000))}, *(extra or [])]
        raw = self.w.call("createrawtransaction", [{"txid": txid, "vout": int(vout)}], outs)
        funded = self.w.call("fundrawtransaction", raw, {"fee_rate": fee_rate, "changePosition": len(outs),
                                                          "add_inputs": True})
        return self._sign_send(funded["hex"])


class AlkanesCase:
    """Test helpers; the test class has cfg, node, ord and mine()."""
    @property
    def alk(self):
        if not self.cfg.get("alkanes_url"):
            return None
        return Alkanes(self.cfg, "regtest")

    def need_alkanes(self):
        if not self.alk:
            self.skipTest("the stand has no alkanes indexer (alkanes_url)")

    def sync_alkanes(self):
        h = self.node.height()
        for _ in range(240):
            if self.alk.height() >= h:
                return
            time.sleep(0.5)
        self.fail("the alkanes indexer did not catch up")

    def mint_diesel(self):
        """A fresh DIESEL mint into the ord wallet: (outpoint, amount in base units)."""
        txid = AlkanesStand(self.cfg).mint_diesel(self.ord.receive())
        self.mine()
        self.sync_alkanes()
        sheet = self.alk.at(f"{txid}:0")
        self.assertEqual(list(sheet), [DIESEL])
        return f"{txid}:0", sheet[DIESEL]
