"""PQSB as an external program: `python3 -m qsb2 ...` run inside $PQSB_HOME.

Nothing of PQSB is imported or copied here (CLAUDE.md rule 7). Deals (`sign_deal`) need the winchxyz fork
(branch `market`); point pqsb_market_home at it, or pqsb_home if it is the fork.
Their output names the temporary lock path; every message we pass on is scrubbed of it first.
"""
import os
import re
import subprocess

from .checks import Refusal, check_no_force

NETWORK = {"mainnet": "main", "testnet": "test", "signet": "signet", "regtest": "regtest"}
FUND_RE = re.compile(r"^fund once: ([a-z0-9]+)$", re.M)
DEAL_RE = re.compile(r": deal ([0-9a-f]{64})\. Broadcast it from your own node\.$", re.M)
SPEND_RE = re.compile(r": spend ([0-9a-f]{64})\. Broadcast it from your own node\.$", re.M)
CHECKS_RE = re.compile(r"^model: (?P<model>[^;]*); consensus library: (?P<cons>[^;]*); relay rules: (?P<relay>[^;]*); "
                       r"vsize (?P<vsize>[0-9,]+)$", re.M)


class PqsbError(Refusal):
    pass


class Pqsb:
    def __init__(self, cfg, market=False):
        self.home = (cfg.get("pqsb_market_home") or cfg.get("pqsb_home")) if market else cfg.get("pqsb_home")
        self.python = cfg.get("pqsb_python") or "python3"
        self.extra_env = cfg.get("pqsb_env") or {}
        if not self.home or not os.path.isdir(os.path.join(self.home, "qsb2")):
            raise PqsbError("PQSB not found: set PQSB_HOME (or pqsb_home in config.json) to the folder that holds "
                            "qsb2/ (pqai-btc-everything/implementation-app in Espresso's repository)")

    def _env(self):
        env = dict(os.environ)
        for k, v in self.extra_env.items():
            if k == "PATH_PREPEND":
                env["PATH"] = v + os.pathsep + env.get("PATH", "")
            else:
                env[k] = v
        return env

    def _run(self, args, scrub=()):
        check_no_force(args)
        r = subprocess.run([self.python, "-m", "qsb2", *args], cwd=self.home, capture_output=True, text=True,
                           env=self._env(), timeout=24 * 3600)
        out = _scrub(r.stdout, scrub)
        err = _scrub(r.stderr, scrub)
        return r.returncode, out, err

    def version(self):
        r = subprocess.run(["git", "-C", self.home, "rev-parse", "HEAD"], capture_output=True, text=True)
        return r.stdout.strip() if r.returncode == 0 else "unknown"

    def new_lock(self, lock_path, level, network):
        """Make a lock at lock_path (which must not exist); return the address PQSB printed."""
        code, out, err = self._run(["p2wsh", "new", lock_path, "--level", str(level), "--network", NETWORK[network]],
                                   scrub=(os.path.dirname(lock_path),))
        if code != 0:
            raise PqsbError(f"PQSB p2wsh new failed: {_tail(err or out)}")
        m = FUND_RE.findall(out)
        if len(m) != 1:
            raise PqsbError("PQSB p2wsh new: no single 'fund once: <address>' line in its output")
        return m[0]

    def spend(self, lock_path, outpoint, amount, to, fee, funding_path):
        """Build and sign the spend. Returns (raw hex, txid, checks dict). PQSB rewrites lock_path with spent_by."""
        tmp = os.path.dirname(lock_path)
        args = ["p2wsh", "spend", lock_path, "--outpoint", outpoint, "--amount", str(amount), "--to", to,
                "--fee", str(fee), "--funding", funding_path]
        code, out, err = self._run(args, scrub=(tmp,))
        if code != 0:
            raise PqsbError(f"PQSB p2wsh spend refused or failed: {_tail(err or out)}")
        m = SPEND_RE.findall(out)
        c = CHECKS_RE.search(out)
        if len(m) != 1 or not c:
            raise PqsbError("PQSB p2wsh spend: output not in the expected format; not using it")
        checks = {k: v.strip() for k, v in c.groupdict().items()}
        # consensus library is 'accepted', 'REFUSED', or 'not built' (verifier/ not compiled); testmempoolaccept follows
        if checks["model"] != "accepted" or checks["relay"] != "all hold" or checks["cons"] not in ("accepted", "not built"):
            raise PqsbError(f"PQSB's own checks did not all pass: {checks}")
        hex_path = os.path.splitext(lock_path)[0] + ".spend.hex"
        with open(hex_path) as f:
            raw = f.read().strip()
        if not re.fullmatch(r"[0-9a-f]+", raw):
            raise PqsbError("PQSB's spend.hex is not hex")
        return raw, m[0], checks


    def check_deals(self, network=None):
        """Refuse unless this PQSB has the fork's `p2wsh sign-deal` and, on mainnet, a working consensus verifier
        (PQSB refuses to sign a mainnet deal without one: better to learn it at `market sell` than at `accept`)."""
        code, out, err = self._run(["p2wsh", "sign-deal", "--help"])
        if code != 0 or "--input" not in out:
            raise PqsbError("this PQSB cannot sign deals: the market needs the winchxyz fork of PQSB (branch market). "
                            "Set pqsb_market_home in config.json to its implementation-app folder.")
        if network == "mainnet":
            r = subprocess.run([self.python, "-c", "from qsb2.check import require_verifier; require_verifier()"],
                               cwd=self.home, capture_output=True, text=True, env=self._env(), timeout=60)
            if r.returncode != 0:
                raise PqsbError(f"the PQSB at {self.home} has no working consensus verifier, and PQSB signs no "
                                "mainnet deal without one: build it with cargo build --release in its verifier/ folder")

    def check_lock(self, lock_path):
        """PQSB loads a lock file it did not write (one the page made): from_json rebuilds the lock from the secrets,
        refuses a script that differs, and Lock's own checks refuse secrets that break the setup rules."""
        code = ("import json, sys\n"
                "from qsb2 import p2wsh_pins\n"
                "lock = p2wsh_pins.from_json(json.load(open(sys.argv[1])))\n"
                "print(lock.ops(), lock.n, lock.k, *lock.D)\n")
        r = subprocess.run([self.python, "-c", code, lock_path], cwd=self.home, capture_output=True, text=True,
                           env=self._env(), timeout=120)
        if r.returncode != 0:
            raise PqsbError(f"PQSB refuses this lock file: {_tail(_scrub(r.stderr, (os.path.dirname(lock_path),)))}")
        return r.stdout.split()

    def sign_deal(self, lock_path, deal_path, index, amount, funding_path):
        """The lock's signature in a deal (fork: p2wsh sign-deal). Returns (raw hex, txid, checks dict)."""
        tmp = os.path.dirname(lock_path)
        args = ["p2wsh", "sign-deal", lock_path, "--tx", deal_path, "--input", str(index), "--amount", str(amount),
                "--funding", funding_path]
        code, out, err = self._run(args, scrub=(tmp,))
        if code != 0:
            raise PqsbError(f"PQSB p2wsh sign-deal refused or failed: {_tail(err or out)}")
        m = DEAL_RE.findall(out)
        c = CHECKS_RE.search(out)
        if len(m) != 1 or not c:
            raise PqsbError("PQSB p2wsh sign-deal: output not in the expected format; not using it")
        checks = {k: v.strip() for k, v in c.groupdict().items()}
        if checks["model"] != "accepted" or checks["relay"] != "all hold" or checks["cons"] not in ("accepted", "not built"):
            raise PqsbError(f"PQSB's own checks did not all pass: {checks}")
        with open(os.path.splitext(lock_path)[0] + ".spend.hex") as f:
            raw = f.read().strip()
        if not re.fullmatch(r"[0-9a-f]+", raw):
            raise PqsbError("PQSB's spend.hex is not hex")
        return raw, m[0], checks


def _scrub(text, paths):
    for p in paths:
        if p:
            text = text.replace(p, "<tmp>")
    return text


def _tail(text, n=400):
    text = text.strip().splitlines()
    return (text[-1] if text else "no output")[:n]
