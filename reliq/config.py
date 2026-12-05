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
    "confirm_timeout": 3600,
    "poll_interval": 2.0,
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
    for k in ("pqsb_home", "bitcoin_cli", "ord"):
        if cfg.get(k):
            cfg[k] = os.path.expanduser(cfg[k])
    cfg["network"] = network
    return cfg
