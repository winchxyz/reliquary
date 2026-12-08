"""BRC-20 transfer inscriptions must not go into a lock.

A BRC-20 transfer inscription carries its balance until its first send: whoever receives it gets the balance.
Sending one to a lock credits the balance to the lock's address and leaves the inscription empty. Taking the balance
out again needs a new transfer inscription made at the lock's address and then spent by the lock, which a lock that
signs once cannot do next to the first deposit. So reliq refuses them before it makes a lock.
"""
import json
import urllib.request

from .checks import Refusal

CONTENT_URL = {"mainnet": "https://ord.xverse.app/content/"}
MAX_BYTES = 4096


def brc20_op(content):
    """{"op", "tick", "amt"} if `content` (bytes) is a BRC-20 inscription, else None."""
    try:
        d = json.loads(content.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return None
    if not isinstance(d, dict) or str(d.get("p", "")).lower() != "brc-20":
        return None
    return {"op": str(d.get("op", "")).lower(), "tick": str(d.get("tick", "")), "amt": str(d.get("amt", ""))}


def content_url(cfg, network):
    if cfg.get("content_url"):
        return cfg["content_url"]
    if network in CONTENT_URL:
        return CONTENT_URL[network]
    return cfg["ord_url"].rstrip("/") + "/content/"


def fetch_content(url):
    req = urllib.request.Request(url, headers={"User-Agent": "reliq"})
    with urllib.request.urlopen(req, timeout=20) as r:
        return r.read(MAX_BYTES + 1)


def check_not_brc20_transfer(cfg, network, iid, warn, fetch=fetch_content):
    try:
        content = fetch(content_url(cfg, network) + iid)
    except Exception as e:                       # noqa: BLE001 - an unreachable content server only warns
        warn(f"could not read the inscription's content to check it is not a BRC-20 transfer ({e})")
        return
    if len(content) > MAX_BYTES:
        return                                   # far bigger than any BRC-20 inscription
    op = brc20_op(content)
    if op and op["op"] == "transfer":
        raise Refusal(f"{iid} is a BRC-20 transfer inscription ({op['amt']} {op['tick']}). Sending it to a lock "
                      "would credit the balance to the lock's address and leave the inscription empty, and a lock "
                      "that signs once cannot send that balance on. Nothing was done.")


__all__ = ["brc20_op", "check_not_brc20_transfer"]
