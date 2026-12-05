"""Vault folders, their state, and the encrypted lock file.

Layout: $RELIQ_HOME/<network>/<vault-id>/{lock.enc, meta.json, fund.hex, spend.hex}
Plaintext lock files only ever exist under $RELIQ_HOME/tmp/<random>/ (mode 700), wiped in finally blocks and at the
start of every run.
"""
import base64
import contextlib
import fcntl
import hashlib
import json
import os
import secrets
import shutil
import tempfile
import time

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from .checks import Refusal

FORMAT_VERSION = 1
KDF = {"name": "scrypt", "n": 2 ** 17, "r": 8, "p": 1, "dklen": 32}
SCRYPT_MAXMEM = 2 ** 28          # 256 MiB; N=2^17, r=8 needs 128 MiB
MIN_PASSPHRASE = 8

STATES = ("created", "backed-up", "funding", "funded", "spent-pending", "spent")


class WrongPassphrase(Refusal):
    pass


# ---------------------------------------------------------------- encryption
def _aad(vault_id, network):
    return f"reliquary|{vault_id}|{network}".encode()


def _derive(passphrase, salt, kdf):
    if kdf.get("name") != "scrypt":
        raise Refusal(f"unknown key derivation {kdf.get('name')!r}")
    return hashlib.scrypt(passphrase.encode("utf-8"), salt=salt, n=kdf["n"], r=kdf["r"], p=kdf["p"],
                          maxmem=SCRYPT_MAXMEM, dklen=kdf["dklen"])


def encrypt(plaintext, passphrase, vault_id, network):
    """Bytes of the lock.enc JSON for `plaintext`."""
    salt = secrets.token_bytes(16)
    nonce = secrets.token_bytes(12)
    key = _derive(passphrase, salt, KDF)
    ct = AESGCM(key).encrypt(nonce, plaintext, _aad(vault_id, network))
    b64 = lambda b: base64.b64encode(b).decode()
    doc = {"v": FORMAT_VERSION, "cipher": "aes-256-gcm", "kdf": KDF, "salt": b64(salt), "nonce": b64(nonce),
           "ct": b64(ct)}
    return (json.dumps(doc, indent=1) + "\n").encode()


def decrypt(blob, passphrase, vault_id, network):
    try:
        doc = json.loads(blob)
        if doc.get("v") != FORMAT_VERSION or doc.get("cipher") != "aes-256-gcm":
            raise Refusal("lock.enc has an unknown format version")
        salt = base64.b64decode(doc["salt"])
        nonce = base64.b64decode(doc["nonce"])
        ct = base64.b64decode(doc["ct"])
        kdf = doc["kdf"]
    except (ValueError, KeyError, TypeError) as e:
        raise Refusal(f"lock.enc is damaged ({type(e).__name__})") from None
    key = _derive(passphrase, salt, kdf)
    try:
        return AESGCM(key).decrypt(nonce, ct, _aad(vault_id, network))
    except InvalidTag:
        raise WrongPassphrase("wrong passphrase (or lock.enc belongs to another vault)") from None


# ---------------------------------------------------------------- files
def write_atomic(path, data, mode=0o600):
    """Write bytes to path via a temp file in the same folder, fsync, rename."""
    d = os.path.dirname(path)
    fd, tmp = tempfile.mkstemp(prefix=".tmp-", dir=d)
    try:
        os.fchmod(fd, mode)
        with os.fdopen(fd, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except BaseException:
        with contextlib.suppress(FileNotFoundError):
            os.unlink(tmp)
        raise
    dfd = os.open(d, os.O_RDONLY)
    try:
        os.fsync(dfd)
    finally:
        os.close(dfd)


def _shred_tree(path):
    """Overwrite every file under path with zeros, then remove the tree. Best effort on modern filesystems."""
    for root, _dirs, files in os.walk(path):
        for name in files:
            p = os.path.join(root, name)
            with contextlib.suppress(OSError):
                size = os.path.getsize(p)
                with open(p, "r+b") as f:
                    f.write(b"\0" * size)
                    f.flush()
                    os.fsync(f.fileno())
    shutil.rmtree(path, ignore_errors=True)


class Home:
    """$RELIQ_HOME: vault folders, the temp area for plaintext, and a process lock."""

    def __init__(self, path):
        self.path = os.path.abspath(path)
        self._lock_fd = None

    @property
    def tmp(self):
        return os.path.join(self.path, "tmp")

    def ensure(self):
        os.makedirs(self.path, mode=0o700, exist_ok=True)

    def acquire(self):
        """One reliq process at a time per home: they share the temp area and the vaults."""
        self.ensure()
        fd = os.open(os.path.join(self.path, ".lock"), os.O_RDWR | os.O_CREAT, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            os.close(fd)
            raise Refusal(f"another reliq is running on {self.path}") from None
        self._lock_fd = fd
        self.wipe_tmp()

    def wipe_tmp(self):
        """Remove leftover plaintext from a run that was killed. Only called while holding the lock."""
        if os.path.isdir(self.tmp):
            for name in os.listdir(self.tmp):
                _shred_tree(os.path.join(self.tmp, name))

    def tmp_leftovers(self):
        return os.listdir(self.tmp) if os.path.isdir(self.tmp) else []

    @contextlib.contextmanager
    def plaintext_dir(self):
        os.makedirs(self.tmp, mode=0o700, exist_ok=True)
        os.chmod(self.tmp, 0o700)
        d = tempfile.mkdtemp(dir=self.tmp)        # mode 700
        try:
            yield d
        finally:
            _shred_tree(d)

    def network_dir(self, network):
        return os.path.join(self.path, network)

    def vaults(self, network=None):
        nets = [network] if network else sorted(n for n in os.listdir(self.path)
                                                 if os.path.isdir(os.path.join(self.path, n)) and n != "tmp") \
            if os.path.isdir(self.path) else []
        out = []
        for net in nets:
            nd = self.network_dir(net)
            if not os.path.isdir(nd):
                continue
            for vid in sorted(os.listdir(nd)):
                if os.path.exists(os.path.join(nd, vid, "meta.json")):
                    out.append(Vault(self, net, vid))
        return out

    def find(self, vault_id):
        hits = [v for v in self.vaults() if v.id == vault_id]
        if not hits:
            raise Refusal(f"no vault {vault_id} in {self.path}")
        if len(hits) > 1:
            raise Refusal(f"vault id {vault_id} exists on several networks")
        return hits[0]

    def new_vault(self, network, meta):
        vid = time.strftime("%Y%m%d") + "-" + secrets.token_hex(4)
        v = Vault(self, network, vid)
        os.makedirs(v.dir, mode=0o700)
        v.meta = dict(meta, id=vid, network=network, state="created", created=_now())
        v.save()
        return v


def _now():
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


class Vault:
    def __init__(self, home, network, vid):
        self.home = home
        self.network = network
        self.id = vid
        self.dir = os.path.join(home.network_dir(network), vid)
        self._meta = None

    def path(self, name):
        return os.path.join(self.dir, name)

    @property
    def meta(self):
        if self._meta is None:
            with open(self.path("meta.json")) as f:
                self._meta = json.load(f)
        return self._meta

    @meta.setter
    def meta(self, value):
        self._meta = value

    def save(self, **changes):
        """Apply changes and rewrite meta.json atomically. One call = one state transition on disk."""
        m = dict(self.meta)
        m.update(changes)
        if m.get("state") not in STATES:
            raise ValueError(f"bad state {m.get('state')}")
        m["updated"] = _now()
        write_atomic(self.path("meta.json"), (json.dumps(m, indent=1, sort_keys=True) + "\n").encode(), 0o600)
        self._meta = m

    def reload(self):
        self._meta = None
        return self.meta

    def write_file(self, name, data):
        write_atomic(self.path(name), data, 0o600)

    def read_file(self, name):
        with open(self.path(name), "rb") as f:
            return f.read()

    def has(self, name):
        return os.path.exists(self.path(name))

    # lock.enc -------------------------------------------------------
    def decrypt_lock(self, passphrase):
        return decrypt(self.read_file("lock.enc"), passphrase, self.id, self.network)

    def store_lock(self, plaintext, passphrase):
        """Encrypt, write lock.enc atomically, read it back from disk and check it decrypts to the same bytes."""
        self.write_file("lock.enc", encrypt(plaintext, passphrase, self.id, self.network))
        back = self.decrypt_lock(passphrase)
        if back != plaintext:
            raise Refusal("lock.enc read back does not match the lock file: backup not verified")
        return back
