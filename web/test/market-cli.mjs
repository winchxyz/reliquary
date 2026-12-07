// node test/market-cli.mjs < request.json. Used by tests/test_market.py to run the page's deal code.
//   {"build": opts}                      -> buildOffer(opts)
//   {"finish": {"signed", "built"}}      -> {"raw": offerFromSigned(signed, built)}
//   {"event": {"seckey", "listing", "raw"}} -> offerEvent(...)
//   {"listing": event}                   -> parseListing(event)
import { buildOffer, offerFromSigned, offerEvent, parseListing } from "../src/market.js";
import { hex } from "@scure/base";

let input = "";
process.stdin.setEncoding("utf8");
for await (const chunk of process.stdin) input += chunk;
const req = JSON.parse(input);
try {
  let out;
  if (req.build) out = buildOffer(req.build);
  else if (req.finish) out = { raw: offerFromSigned(req.finish.signed, req.finish.built) };
  else if (req.event) out = offerEvent(hex.decode(req.event.seckey), req.event.listing, req.event.raw);
  else if (req.listing) out = parseListing(req.listing);
  process.stdout.write(JSON.stringify(out));
} catch (e) {
  process.stdout.write(JSON.stringify({ error: String(e.message || e) }));
  process.exitCode = 3;
}
