"""Nostr, for listings and offers: events (NIP-01), signed with BIP 340, sent to public relays over WebSocket.

No relay of ours and no server: listings and offers sit on public relays, and every event read back is checked
(its id and its signature) before anything uses it. A relay can hide or delay an event; it cannot forge one.

The WebSocket client is the least RFC 6455 needs: one text message out at a time, text messages in, pings answered.
"""
import base64
import contextlib
import hashlib
import json
import os
import secrets
import socket
import ssl
import struct
import time
import urllib.parse

from . import secp
from .checks import Refusal

DEFAULT_RELAYS = ["wss://relay.damus.io", "wss://nos.lol", "wss://relay.primal.net", "wss://relay.nostr.band"]


class NostrError(Refusal):
    pass


# ---------------------------------------------------------------- events
def event_id(ev):
    data = json.dumps([0, ev["pubkey"], ev["created_at"], ev["kind"], ev["tags"], ev["content"]],
                      separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(data.encode()).hexdigest()


def sign_event(seckey, kind, tags, content, created_at=None):
    ev = {"pubkey": secp.xonly_pub(seckey).hex(), "created_at": int(created_at or time.time()), "kind": kind,
          "tags": tags, "content": content}
    ev["id"] = event_id(ev)
    ev["sig"] = secp.schnorr_sign(bytes.fromhex(ev["id"]), seckey).hex()
    return ev


def valid_event(ev):
    try:
        if not (isinstance(ev, dict) and isinstance(ev["tags"], list) and isinstance(ev["content"], str)
                and isinstance(ev["kind"], int) and isinstance(ev["created_at"], int)):
            return False
        if event_id(ev) != ev["id"]:
            return False
        return secp.schnorr_verify(bytes.fromhex(ev["id"]), bytes.fromhex(ev["pubkey"]), bytes.fromhex(ev["sig"]))
    except (KeyError, ValueError, TypeError):
        return False


def tag(ev, name):
    """The first value of tag `name`, or None."""
    for t in ev.get("tags", []):
        if t and t[0] == name and len(t) > 1:
            return t[1]
    return None


def load_key(home_path):
    """reliq's Nostr key, made once in $RELIQ_HOME/nostr.key (mode 600). It signs listings only."""
    path = os.path.join(home_path, "nostr.key")
    if not os.path.exists(path):
        os.makedirs(home_path, mode=0o700, exist_ok=True)
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w") as f:
            while True:
                k = secrets.token_bytes(32)
                if 0 < int.from_bytes(k, "big") < secp.N:
                    break
            f.write(k.hex() + "\n")
    with open(path) as f:
        return bytes.fromhex(f.read().strip())


# ---------------------------------------------------------------- WebSocket
class WebSocket:
    def __init__(self, url, timeout=10):
        u = urllib.parse.urlsplit(url)
        if u.scheme not in ("ws", "wss"):
            raise NostrError(f"{url}: not a ws:// or wss:// address")
        port = u.port or (443 if u.scheme == "wss" else 80)
        raw = socket.create_connection((u.hostname, port), timeout=timeout)
        self.sock = ssl.create_default_context().wrap_socket(raw, server_hostname=u.hostname) \
            if u.scheme == "wss" else raw
        key = base64.b64encode(secrets.token_bytes(16)).decode()
        path = (u.path or "/") + (f"?{u.query}" if u.query else "")
        host = u.hostname + (f":{u.port}" if u.port else "")
        self.sock.sendall((f"GET {path} HTTP/1.1\r\nHost: {host}\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                           f"Sec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n"
                           f"User-Agent: reliquary\r\n\r\n").encode())
        head = b""
        while b"\r\n\r\n" not in head:
            chunk = self.sock.recv(1)
            if not chunk:
                raise NostrError(f"{url}: closed during the handshake")
            head += chunk
            if len(head) > 16384:
                raise NostrError(f"{url}: handshake too long")
        status = head.split(b"\r\n", 1)[0]
        if b" 101 " not in status + b" ":
            raise NostrError(f"{url}: no WebSocket ({status.decode(errors='replace')[:80]})")
        self.buf = b""

    def send(self, text):
        data = text.encode()
        n = len(data)
        head = b"\x81" + (bytes([0x80 | n]) if n < 126 else
                          (bytes([0x80 | 126]) + struct.pack(">H", n) if n < 65536 else
                           bytes([0x80 | 127]) + struct.pack(">Q", n)))
        mask = secrets.token_bytes(4)
        self.sock.sendall(head + mask + bytes(b ^ mask[i % 4] for i, b in enumerate(data)))

    def _read(self, n):
        while len(self.buf) < n:
            chunk = self.sock.recv(65536)
            if not chunk:
                raise NostrError("relay closed the connection")
            self.buf += chunk
        out, self.buf = self.buf[:n], self.buf[n:]
        return out

    def recv(self):
        """The next text message (fragments joined); answers pings. None when the relay closes."""
        parts = []
        while True:
            b0, b1 = self._read(2)
            op, n = b0 & 0x0F, b1 & 0x7F
            if n == 126: n = struct.unpack(">H", self._read(2))[0]
            elif n == 127: n = struct.unpack(">Q", self._read(8))[0]
            mask = self._read(4) if b1 & 0x80 else None
            payload = self._read(n)
            if mask: payload = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
            if op == 0x8: return None
            if op == 0x9:
                self._pong(payload); continue
            if op in (0x1, 0x0, 0x2):
                parts.append(payload)
                if b0 & 0x80:
                    return b"".join(parts).decode(errors="replace")

    def _pong(self, payload):
        mask = secrets.token_bytes(4)
        self.sock.sendall(bytes([0x8A, 0x80 | len(payload)]) + mask
                          + bytes(b ^ mask[i % 4] for i, b in enumerate(payload)))

    def close(self):
        with contextlib.suppress(OSError):
            self.sock.sendall(b"\x88\x80" + secrets.token_bytes(4))
            self.sock.close()


# ---------------------------------------------------------------- relays
class Relays:
    def __init__(self, urls, timeout=8, say=None):
        self.urls = list(urls)
        self.timeout = timeout
        self.say = say or (lambda m: None)

    def publish(self, ev):
        """Send ev to every relay; returns the relays that answered OK true. Refuses if none did."""
        ok, why = [], []
        for url in self.urls:
            try:
                ws = WebSocket(url, self.timeout)
                try:
                    ws.send(json.dumps(["EVENT", ev]))
                    end = time.time() + self.timeout
                    while time.time() < end:
                        ws.sock.settimeout(max(0.1, end - time.time()))
                        m = json.loads(ws.recv() or "null")
                        if isinstance(m, list) and m[:2] == ["OK", ev["id"]]:
                            (ok.append(url) if m[2] else why.append(f"{url}: {m[3] if len(m) > 3 else 'refused'}"))
                            break
                finally:
                    ws.close()
            except (OSError, ValueError, NostrError) as e:
                why.append(f"{url}: {e}")
        if not ok:
            raise NostrError("no relay took the event: " + "; ".join(why)[:400])
        return ok

    def query(self, filters, limit_wait=None):
        """Events matching any filter, from every relay that answers, each checked and counted once."""
        seen = {}
        for url in self.urls:
            try:
                ws = WebSocket(url, self.timeout)
            except (OSError, NostrError) as e:
                self.say(f"warning: {url} not reachable ({e})")
                continue
            try:
                sid = secrets.token_hex(6)
                ws.send(json.dumps(["REQ", sid, *filters]))
                end = time.time() + (limit_wait or self.timeout)
                while time.time() < end:
                    ws.sock.settimeout(max(0.1, end - time.time()))
                    try:
                        msg = ws.recv()
                    except (socket.timeout, ssl.SSLError):
                        break
                    if msg is None:
                        break
                    m = json.loads(msg)
                    if m[:2] == ["EOSE", sid]:
                        break
                    if m[:2] == ["EVENT", sid] and len(m) > 2 and valid_event(m[2]):
                        seen.setdefault(m[2]["id"], m[2])
                with contextlib.suppress(OSError, NostrError):
                    ws.send(json.dumps(["CLOSE", sid]))
            except (OSError, ValueError, NostrError) as e:
                self.say(f"warning: {url}: {e}")
            finally:
                ws.close()
        return sorted(seen.values(), key=lambda e: (-e["created_at"], e["id"]))
