"""reliq import: take in a vault made by the page (web/src/pqsblock.js) when a buyer bought without reliq.

The page makes the lock in the browser, encrypts it as reliq does (reliq/vault.py: same scrypt, AES-GCM and
associated data), and gives the buyer a vault file. This reads that file into $RELIQ_HOME as a backed-up vault, after
checking it: the passphrase opens it, PQSB itself rebuilds the lock from its secrets (the script must come out the
same), and the address derived from the script is the one the file names. Then the usual commands take over:
`reliq market buy --resume` for a purchase, `reliq out` once it is funded.
"""
import json
import os
import re

from .addr import p2wsh_address
from .checks import Refusal
from .pqsb import NETWORK as PQSB_NETWORK
from .vault import Vault, _now, decrypt, write_atomic

VAULT_ID = re.compile(r"^\d{8}-[0-9a-f]{8}$")
FILE_VERSION = 1
KEEP = ("asset", "reserve", "level", "deposit", "buy", "created")      # what the page may say about the vault


def read_vault_file(path):
    try:
        with open(path, "rb") as f:
            doc = json.loads(f.read())
    except (OSError, ValueError) as e:
        raise Refusal(f"cannot read {path}: {e}") from None
    if not isinstance(doc, dict) or doc.get("reliquary_vault") != FILE_VERSION:
        raise Refusal(f"{path} is not a Reliquary vault file")
    for k in ("id", "network", "address", "level", "lock_enc", "meta"):
        if k not in doc:
            raise Refusal(f"{path}: no {k}")
    if not VAULT_ID.match(str(doc["id"])):
        raise Refusal(f"{path}: the vault id {doc['id']!r} is not reliq's form")
    if doc["network"] not in PQSB_NETWORK:
        raise Refusal(f"{path}: unknown network {doc['network']!r}")
    return doc


def cmd_import(ctx, path, say):
    doc = read_vault_file(path)
    if doc["network"] != ctx.network:
        raise Refusal(f"the vault file is for {doc['network']}")
    vid = doc["id"]
    if any(v.id == vid for v in ctx.home.vaults()):
        raise Refusal(f"vault {vid} is already here")
    blob = (json.dumps(doc["lock_enc"], indent=1) + "\n").encode() if isinstance(doc["lock_enc"], dict) \
        else str(doc["lock_enc"]).encode()
    passphrase = ctx.io.secret(f"Passphrase of vault {vid} (the one you chose on the page): ")
    plain = decrypt(blob, passphrase, vid, doc["network"])
    try:
        lock = json.loads(plain)
    except ValueError:
        raise Refusal("the decrypted lock file is not JSON") from None
    if lock.get("network") != PQSB_NETWORK[doc["network"]]:
        raise Refusal("the lock file is for another network")
    if lock.get("spent_by"):
        raise Refusal("the lock file records a spend")
    address = p2wsh_address(lock["script"], doc["network"])
    if address != doc["address"]:
        raise Refusal(f"the lock's script gives {address}, not the file's {doc['address']}")
    with ctx.home.plaintext_dir() as d:
        p = os.path.join(d, "lock.json")
        with open(p, "wb") as f:
            f.write(plain)
        ctx.pqsb.check_lock(p)               # PQSB rebuilds the lock from its secrets: same script, setup rules met
    level = int(doc["level"])
    if lock.get("limits") is None or level not in (64, 72, 80, 88):
        raise Refusal(f"level {level} is not one this reliq takes")
    v = Vault(ctx.home, doc["network"], vid)
    os.makedirs(v.dir, mode=0o700)
    write_atomic(v.path("lock.enc"), blob, 0o600)
    if decrypt(v.read_file("lock.enc"), passphrase, vid, doc["network"]) != plain:
        raise Refusal("lock.enc read back does not match: not imported")
    meta = {k: doc["meta"][k] for k in KEEP if k in doc["meta"]}
    meta.update(id=vid, network=doc["network"], state="backed-up", address=address, level=level,
                pqsb_commit="browser", made_by="page", imported=_now())
    meta.setdefault("created", _now())
    meta.setdefault("reserve", 0)
    if "asset" not in meta:
        raise Refusal("the vault file names no asset")
    v.meta = meta
    v.save()
    say(f"vault {vid} imported: lock {address}, level {level} (PQSB rebuilt it from its secrets; the script matches)")
    if meta.get("deposit") == "deal":
        say(f"Next: reliq market buy --resume {vid}   (waits for the deal and marks the vault funded)")
    return v
