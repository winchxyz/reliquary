#!/usr/bin/env bash
# Start a regtest stand for Reliquary: bitcoind (-txindex), ord server (--index-runes), an ord wallet with coins
# and a test rune. Writes a reliq config to $STAND/config.json (use it as $RELIQ_HOME/config.json or as
# RELIQ_TEST_STAND for tests/test_regtest.py).
#
#   BITCOIN_BIN=~/opt/bitcoin-32.1/bin ORD=~/opt/ord/ord PQSB_HOME=~/pqsb/.../implementation-app \
#     scripts/regtest-stand.sh [up|down]
#
# Optional: STAND (default ~/.reliquary-stand), RPCPORT (18743), P2PPORT (18744), ORDPORT (8780).
# Regtest only. The ord wallet's mnemonic is written to $STAND/ord-wallet-create.json and never printed.
set -euo pipefail

: "${BITCOIN_BIN:?set BITCOIN_BIN to the folder with bitcoind and bitcoin-cli}"
: "${ORD:?set ORD to the ord binary}"
: "${PQSB_HOME:?set PQSB_HOME to PQSB implementation-app}"
STAND=${STAND:-$HOME/.reliquary-stand}
RPCPORT=${RPCPORT:-18743}
P2PPORT=${P2PPORT:-18744}
ORDPORT=${ORDPORT:-8780}
RUNE=${RUNE:-RELIQUARYTESTRUNE}
BTCDIR=$STAND/btc
ORDURL=http://127.0.0.1:$ORDPORT

btc() { "$BITCOIN_BIN/bitcoin-cli" -regtest -datadir="$BTCDIR" -rpcport="$RPCPORT" "$@"; }
ord_() {
  "$ORD" --regtest --index-runes --bitcoin-rpc-url "127.0.0.1:$RPCPORT" \
    --cookie-file "$BTCDIR/regtest/.cookie" --data-dir "$STAND/ord" "$@"
}
ordw() { ord_ wallet --server-url "$ORDURL" "$@"; }
ordget() { curl -sf -H 'Accept: application/json' "$ORDURL$1"; }
mine() { btc generatetoaddress "${1:-1}" "$(cat "$STAND/miner.addr")" >/dev/null; }
ordsync() {
  local tip; tip=$(btc getblockcount)
  for _ in $(seq 1 120); do [ "$(ordget /blockheight)" = "$tip" ] && return 0; sleep 1; done
  echo "ord did not reach height $tip" >&2; return 1
}

if [ "${1:-up}" = down ]; then
  pkill -f -- "--data-dir $STAND/ord server" 2>/dev/null || true
  btc stop 2>/dev/null || true
  echo "stand stopped (data kept in $STAND)"
  exit 0
fi

mkdir -p "$BTCDIR" "$STAND/ord"
if ! btc getblockchaininfo >/dev/null 2>&1; then
  # -deprecatedrpc=bip125: ord 0.29.1 reads bip125-replaceable, which Bitcoin Core 32 dropped (STAGE0-RESULTS.md)
  "$BITCOIN_BIN/bitcoind" -regtest -datadir="$BTCDIR" -rpcport="$RPCPORT" -port="$P2PPORT" \
    -txindex -fallbackfee=0.0001 -deprecatedrpc=bip125 -daemon
  for _ in $(seq 1 30); do btc getblockchaininfo >/dev/null 2>&1 && break; sleep 1; done
fi
if ! ordget /blockheight >/dev/null 2>&1; then
  setsid nohup "$ORD" --regtest --index-runes --bitcoin-rpc-url "127.0.0.1:$RPCPORT" \
    --cookie-file "$BTCDIR/regtest/.cookie" --data-dir "$STAND/ord" \
    server --address 127.0.0.1 --http-port "$ORDPORT" --polling-interval 1s \
    > "$STAND/ord-server.log" 2>&1 < /dev/null &
  for _ in $(seq 1 60); do ordget /blockheight >/dev/null 2>&1 && break; sleep 1; done
fi

if [ ! -f "$STAND/miner.addr" ]; then
  ordw create > "$STAND/ord-wallet-create.json"
  chmod 600 "$STAND/ord-wallet-create.json"
  ordw receive | python3 -c 'import sys,json;print(json.load(sys.stdin)["addresses"][0])' > "$STAND/miner.addr"
  mine 101
fi
ordsync

if ! ordw balance | python3 -c "import sys,json;sys.exit(0 if '$RUNE' in (json.load(sys.stdin).get('runes') or {}) else 1)"; then
  echo "etching $RUNE (ord waits for the commit to mature; mining meanwhile) ..."
  echo "reliquary test rune" > "$STAND/rune-note.txt"
  cat > "$STAND/etch.yaml" <<EOF
mode: separate-outputs
etching:
  rune: $RUNE
  divisibility: 0
  premine: '100000'
  supply: '100000'
  symbol: R
  turbo: false
inscriptions:
  - file: $STAND/rune-note.txt
EOF
  ordw batch --fee-rate 1 --batch "$STAND/etch.yaml" > "$STAND/etch.json" 2> "$STAND/etch.err" &
  BPID=$!
  for _ in $(seq 1 90); do kill -0 $BPID 2>/dev/null || break; mine 1; sleep 2; done
  wait $BPID || { echo "etching failed:"; cat "$STAND/etch.err"; exit 1; }
  mine 1; ordsync
fi

python3 - "$STAND" "$BITCOIN_BIN" "$ORD" "$PQSB_HOME" "$RPCPORT" "$ORDURL" "$RUNE" <<'EOF'
import json, os, sys
stand, bitcoin_bin, ord_bin, pqsb_home, rpcport, ordurl, rune = sys.argv[1:]
btcdir = os.path.join(stand, "btc")
cfg = {
    "pqsb_home": pqsb_home,
    "pqsb_env": {"PATH_PREPEND": "/usr/local/cuda/bin"},
    "networks": {"regtest": {
        "bitcoin_cli": os.path.join(bitcoin_bin, "bitcoin-cli"),
        "bitcoin_cli_args": ["-regtest", f"-datadir={btcdir}", f"-rpcport={rpcport}"],
        "ord": ord_bin,
        "ord_args": ["--regtest", "--index-runes", "--bitcoin-rpc-url", f"127.0.0.1:{rpcport}",
                     "--cookie-file", os.path.join(btcdir, "regtest", ".cookie"),
                     "--data-dir", os.path.join(stand, "ord")],
        "ord_url": ordurl,
        "mine_to": open(os.path.join(stand, "miner.addr")).read().strip(),
        "poll_interval": 0.5,
    }},
    "test_rune": rune,
}
path = os.path.join(stand, "config.json")
with open(path, "w") as f:
    json.dump(cfg, f, indent=1)
print("config written:", path)
EOF
echo "stand up: node height $(btc getblockcount), ord $ORDURL"
