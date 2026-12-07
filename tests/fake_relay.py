"""A Nostr relay in one thread, for tests: ws:// on 127.0.0.1, EVENT / REQ / CLOSE (NIP-01), in memory.

Filters: ids, kinds, authors, #<tag>, limit. Kind 30000-39999 events replace older ones of the same pubkey, kind and
d tag (NIP-01 addressable events). Events with a bad id or signature are refused, as a real relay does.
"""
import base64
import hashlib
import json
import socket
import socketserver
import struct
import threading

from reliq.nostr import valid_event

GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"


def _recv_exact(sock, n):
    b = b""
    while len(b) < n:
        c = sock.recv(n - len(b))
        if not c:
            raise ConnectionError("closed")
        b += c
    return b


def _read_frame(sock):
    h = _recv_exact(sock, 2)
    op, ln = h[0] & 0x0F, h[1] & 0x7F
    if ln == 126:
        ln = struct.unpack(">H", _recv_exact(sock, 2))[0]
    elif ln == 127:
        ln = struct.unpack(">Q", _recv_exact(sock, 8))[0]
    mask = _recv_exact(sock, 4) if h[1] & 0x80 else b"\0\0\0\0"
    data = bytes(b ^ mask[i % 4] for i, b in enumerate(_recv_exact(sock, ln)))
    return op, data


def _send_frame(sock, data, op=1):
    ln = len(data)
    head = bytes([0x80 | op]) + (bytes([ln]) if ln < 126 else
                                 b"\x7e" + struct.pack(">H", ln) if ln < 65536 else b"\x7f" + struct.pack(">Q", ln))
    sock.sendall(head + data)


def matches(ev, f):
    if "ids" in f and ev["id"] not in f["ids"]: return False
    if "kinds" in f and ev["kind"] not in f["kinds"]: return False
    if "authors" in f and ev["pubkey"] not in f["authors"]: return False
    for k, want in f.items():
        if k.startswith("#") and not any(t[:1] == [k[1:]] and len(t) > 1 and t[1] in want for t in ev["tags"]):
            return False
    return True


class Relay:
    def __init__(self):
        self.events = []
        self.lock = threading.Lock()
        relay = self

        class H(socketserver.BaseRequestHandler):
            def handle(self):
                relay._serve(self.request)

        self.server = socketserver.ThreadingTCPServer(("127.0.0.1", 0), H)
        self.server.daemon_threads = True
        self.url = f"ws://127.0.0.1:{self.server.server_address[1]}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()

    def add(self, ev):
        with self.lock:
            if 30000 <= ev["kind"] < 40000:
                d = next((t[1] for t in ev["tags"] if t[:1] == ["d"] and len(t) > 1), "")
                same = [e for e in self.events if e["kind"] == ev["kind"] and e["pubkey"] == ev["pubkey"] and
                        next((t[1] for t in e["tags"] if t[:1] == ["d"] and len(t) > 1), "") == d]
                if any(e["created_at"] > ev["created_at"] for e in same):
                    return
                self.events = [e for e in self.events if e not in same]
            if all(e["id"] != ev["id"] for e in self.events):
                self.events.append(ev)

    def _serve(self, sock):
        req = b""
        while b"\r\n\r\n" not in req:
            c = sock.recv(4096)
            if not c:
                return
            req += c
        key = next(l.split(b":", 1)[1].strip() for l in req.split(b"\r\n") if l.lower().startswith(b"sec-websocket-key"))
        acc = base64.b64encode(hashlib.sha1(key + GUID.encode()).digest())
        sock.sendall(b"HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                     b"Sec-WebSocket-Accept: " + acc + b"\r\n\r\n")
        try:
            while True:
                op, data = _read_frame(sock)
                if op == 8:
                    _send_frame(sock, b"", 8)
                    return
                if op == 9:
                    _send_frame(sock, data, 10)
                    continue
                if op != 1:
                    continue
                m = json.loads(data)
                if m[0] == "EVENT":
                    ev = m[1]
                    ok = valid_event(ev)
                    if ok:
                        self.add(ev)
                    _send_frame(sock, json.dumps(["OK", ev.get("id"), ok, "" if ok else "invalid: bad id or sig"]).encode())
                elif m[0] == "REQ":
                    sid, filters = m[1], m[2:]
                    with self.lock:
                        evs = [e for e in self.events if any(matches(e, f) for f in filters)]
                    evs.sort(key=lambda e: -e["created_at"])
                    lim = min([f.get("limit", 10 ** 9) for f in filters] or [10 ** 9])
                    for e in evs[:lim]:
                        _send_frame(sock, json.dumps(["EVENT", sid, e]).encode())
                    _send_frame(sock, json.dumps(["EOSE", sid]).encode())
        except (ConnectionError, OSError, ValueError):
            return
