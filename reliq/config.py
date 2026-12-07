"""Where the external tools are. Read from $RELIQ_HOME/config.json, then environment overrides.

config.json (every key optional):

{
  "pqsb_home": "/home/me/pqsb/pqai-btc-everything/implementation-app",
  "pqsb_python": "python3",
  "pqsb_env": {"PATH_PREPEND": "/usr/local/cuda/bin"},
  "networks": {
    "regtest": {
      "bitcoin_cli": "/home/me/opt/bitcoin-32.1/bin/bitcoin-cli",
      "bitcoin_cli_args": ["-regtest", "-datadir=/home/me/s0/btc", "-rpcport=18543"],
      "ord": "/home/me/opt/ord/ord",
      "ord_args": ["--regtest", "--index-runes", "--bitcoin-rpc-url", "127.0.0.1:18543", ...],
      "ord_url": "http://127.0.0.1:8080",
      "mine_to": "bcrt1q..."            # regtest only: mine one block after each broadcast
    }
  }
}

Keys under "networks.<name>" override top-level keys of the same name.
Environment: RELIQ_HOME, PQSB_HOME, RELIQ_ORD_URL, RELIQ_BITCOIN_CLI, RELIQ_ORD.

On mainnet nothing but pqsb_home is needed: the chain comes from mempool.space, asset locations from UniSat and
Xverse (both must agree), and deposits are made from your own wallet on the deposit page.
"""
import json
import os

DEFAULTS = {
    "pqsb_home": None,
    "pqsb_python": "python3",
    "pqsb_env": {},
    "bitcoin_cli": "bitcoin-cli",
    "bitcoin_cli_args": [],
    "ord": "ord",
    "ord_args": [],
    "ord_url": "http://127.0.0.1:80",
    "mine_to": None,
    "confirm_timeout": 6 * 3600,
    "poll_interval": 2.0,
    # where the chain and the asset's location come from: "node" (bitcoin-cli) or "public" (Esplora API);
    # "ord" (your ord server) or "public" (UniSat + Xverse APIs). Default: node + ord on regtest, public elsewhere.
    "backend": None,
    "indexer": None,
    "esplora_url": None,
    "unisat_url": None,
    "unisat_api_key": None,
    "xverse_url": None,
    # how the asset reaches the lock: "ord-wallet" (reliq calls ord wallet send) or "external" (your own wallet,
    # through the deposit page). Default: ord-wallet with a node backend, external with the public one.
    "deposit": None,
    "page_url": "https://winchxyz.github.io/reliquary/",
    "index_timeout": None,
    "deposit_timeout": 6 * 3600,
    # the market (docs/MARKETPLACE.md): the PQSB fork that signs deals (default pqsb_home), the Nostr relays
    # (default nostr.DEFAULT_RELAYS), and on regtest only a fee address for tests
    "pqsb_market_home": None,
    "market_relays": None,
    "market_fee_address": None,
}

ENV = {
    "PQSB_HOME": "pqsb_home",
    "RELIQ_ORD_URL": "ord_url",
    "RELIQ_BITCOIN_CLI": "bitcoin_cli",
    "RELIQ_ORD": "ord",
}


def home_path():
    return os.path.expanduser(os.environ.get("RELIQ_HOME") or "~/.reliquary")


def load(home, network):
    cfg = dict(DEFAULTS)
    path = os.path.join(home, "config.json")
    raw = {}
    if os.path.exists(path):
        with open(path) as f:
            raw = json.load(f)
    nets = raw.pop("networks", {}) or {}
    cfg.update(raw)
    cfg.update(nets.get(network, {}))
    for var, key in ENV.items():
        if os.environ.get(var):
            cfg[key] = os.environ[var]
    if network != "regtest":
        cfg["mine_to"] = None             # never mine anywhere but regtest
    if network != "regtest":
        cfg["market_fee_address"] = None   # the fee address is a constant everywhere but regtest
    for k in ("pqsb_home", "pqsb_market_home", "bitcoin_cli", "ord"):
        if cfg.get(k):
            cfg[k] = os.path.expanduser(cfg[k])
    cfg["network"] = network
    public = (cfg["backend"] or ("node" if network == "regtest" else "public")) == "public"
    if not cfg["deposit"]:
        cfg["deposit"] = "external" if public else "ord-wallet"
    if cfg["index_timeout"] is None:
        cfg["index_timeout"] = 120 if network == "regtest" else 2 * 3600
    return cfg
