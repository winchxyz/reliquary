// node test/build-cli.mjs < opts.json  -> buildDeposit(opts) as JSON on stdout. Used by tests/test_deposit_page.py.
import { buildDeposit, checkSigned } from "../src/deposit.js";

let input = "";
process.stdin.setEncoding("utf8");
for await (const chunk of process.stdin) input += chunk;
const req = JSON.parse(input);
try {
  if (req.check) {
    checkSigned(req.check.psbt, req.check.expected, req.check.network);
    process.stdout.write(JSON.stringify({ ok: true }));
  } else {
    process.stdout.write(JSON.stringify(buildDeposit(req)));
  }
} catch (e) {
  process.stdout.write(JSON.stringify({ error: String(e.message || e) }));
  process.exitCode = 3;
}
