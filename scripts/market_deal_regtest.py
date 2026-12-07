"""A whole deal on regtest with a real PQSB lock (the winchxyz fork of PQSB, branch market: `p2wsh sign-deal`).

    python3 scripts/market_deal_regtest.py PQSB_HOME LEVEL [--test-limits] -- <bitcoin-cli> <its args>

1. a lock is made and funded with 10,000 sat (the seller's lock);
2. the buyer's wallet (taproot) signs a padding input and a payment input with SIGHASH_SINGLE;
3. the lock signs last with `sign-deal`, varying only the OP_RETURN nonce;
4. the node accepts and mines it.
"""
import json
import os
import subprocess
import sys
import tempfile
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from market_sighash_spike import parse, ser   # noqa: E402  (minimal tx parse/serialize)

home, level = sys.argv[1], sys.argv[2]
test = '--test-limits' in sys.argv
CLI = sys.argv[sys.argv.index('--') + 1:]


def cli(*a, wallet=None):
    r = subprocess.run(CLI + ([f'-rpcwallet={wallet}'] if wallet else []) + [str(x) for x in a], capture_output=True, text=True)
    if r.returncode: raise RuntimeError(f'{a[0]}: {r.stderr.strip()}')
    try: return json.loads(r.stdout)
    except ValueError: return r.stdout.strip()


def qsb(*a):
    r = subprocess.run([sys.executable, '-m', 'qsb2', *a], cwd=home, capture_output=True, text=True,
                       env={**os.environ, 'PATH': '/usr/local/cuda/bin:' + os.environ['PATH']})
    print(r.stdout.strip())
    if r.returncode: raise RuntimeError(r.stderr.strip())
    return r.stdout


def mine(n=1):
    cli('generatetoaddress', n, cli('getnewaddress', wallet='miner'))


def fund(addr, sats, wallet='miner'):
    txid = cli('sendtoaddress', addr, f'{sats / 1e8:.8f}', wallet=wallet)
    tx = cli('getrawtransaction', txid, 1)
    vout = next(o['n'] for o in tx['vout'] if o['scriptPubKey'].get('address') == addr)
    return txid, vout, tx['hex']


def main():
    for w in ('miner', 'buyer_bech32m', 'seller_bech32'):
        try: cli('loadwallet', w)
        except RuntimeError: pass
    work = tempfile.mkdtemp(prefix='deal-')
    lock_file = os.path.join(work, 'lock.json')
    out = qsb('p2wsh', 'new', lock_file, '--network', 'regtest', '--level', level, *(['--test-limits'] if test else []))
    lock_addr = out.strip().split()[-1]
    ltxid, lvout, lhex = fund(lock_addr, 10_000)
    buyer, seller = 'buyer_bech32m', 'seller_bech32'
    pad = fund(cli('getnewaddress', '', 'bech32m', wallet=buyer), 600)
    pay = fund(cli('getnewaddress', '', 'bech32m', wallet=buyer), 60_000)
    mine()
    recv = cli('getnewaddress', '', 'bech32m', wallet=buyer)        # stands for the buyer's new lock
    change = cli('getnewaddress', '', 'bech32m', wallet=buyer)
    sellpay = cli('getnewaddress', '', 'bech32', wallet=seller)
    fee_addr = cli('getnewaddress', wallet='miner')
    outs = [{recv: '0.00010600'}, {sellpay: '0.00040000'}, {change: '0.00017000'}, {fee_addr: '0.00001000'},
            {'data': '00' * 8}]
    ins = [{'txid': pad[0], 'vout': pad[1], 'sequence': 0xfffffffd}, {'txid': ltxid, 'vout': lvout, 'sequence': 0xfffffffd},
           {'txid': pay[0], 'vout': pay[1], 'sequence': 0xfffffffd}]
    raw = cli('createrawtransaction', json.dumps(ins), json.dumps(outs), 0)
    psbt = cli('utxoupdatepsbt', cli('converttopsbt', raw))
    signed = cli('walletprocesspsbt', psbt, 'true', 'SINGLE', wallet=buyer)['psbt']
    dec = cli('decodepsbt', signed)
    t = parse(raw)
    for k in (0, 2):
        t['ins'][k]['wit'] = [bytes.fromhex(x) for x in dec['inputs'][k]['final_scriptwitness']]
        assert t['ins'][k]['wit'][0][-1] == 0x03
    deal_file, fund_file = os.path.join(work, 'deal.hex'), os.path.join(work, 'funding.hex')
    open(deal_file, 'w').write(ser(t)); open(fund_file, 'w').write(lhex)
    t0 = time.time()
    qsb('p2wsh', 'sign-deal', lock_file, '--tx', deal_file, '--input', '1', '--amount', '10000', '--funding', fund_file)
    secs = time.time() - t0
    final = open(os.path.splitext(lock_file)[0] + '.spend.hex').read().strip()
    res = cli('testmempoolaccept', json.dumps([final]))[0]
    print('testmempoolaccept:', res)
    assert res['allowed'], res
    txid = cli('sendrawtransaction', final)
    mine()
    got = cli('getrawtransaction', txid, 1)
    print(f'mined {txid} in block {got.get("blockhash", "?")[:16]}..., vsize {got["vsize"]}, sign-deal took {secs:.0f} s')
    print('outputs:', [(o['value'], o['scriptPubKey'].get('address', o['scriptPubKey']['asm'][:30])) for o in got['vout']])


if __name__ == '__main__':
    main()
