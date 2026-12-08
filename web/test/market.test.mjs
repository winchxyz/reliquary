// node --test test/market.test.mjs: the page's market code, offline. The deal itself runs on regtest in
// tests/test_market.py (the page's builder, a real wallet's SIGHASH_SINGLE signatures, reliq's checks, the PQSB fork).
import { test } from "node:test";
import assert from "node:assert/strict";
import { hex } from "@scure/base";
import {
  FEE_ADDRESS, LISTING_KIND, TOPIC, assetLabel, buildOffer, latestListings, marketFee, parseListing, signEvent, validEvent,
} from "../src/market.js";

const SK = hex.decode("0000000000000000000000000000000000000000000000000000000000000003");
const LOCK = "bcrt1qrp33g0q5c5txsp9arysrx4k6zdkfs4nce4xj0gdcccefvpysxf3qzf4jry";
const OTHER_LOCK = "bcrt1qft5p2uhsdcdc3l2ua4ap5qqfg4pjaqlp250x7us7a8qqhrxrxfsqseac85";
const PAYOUT = "bcrt1qw508d6qejxtdg4y5r3zarvary0c5xw7kygt080";

function listingEvent(over = {}, createdAt = 1_800_000_000) {
  const t = { d: LOCK, t: TOPIC, network: "regtest", status: "active", asset: `${"bb".repeat(32)}i0`,
    outpoint: `${"aa".repeat(32)}:0`, value: "10000", offset: "0", level: "80", price: "20000", payout: PAYOUT,
    fee: String(marketFee(20000)), ...over };
  return signEvent(SK, LISTING_KIND, Object.entries(t).map(([k, v]) => [k, v]), "for sale", createdAt);
}

test("fee", () => {
  assert.equal(marketFee(20_000), 1_000);
  assert.equal(marketFee(500_000), 5_000);
  assert.match(FEE_ADDRESS.mainnet, /^bc1p/);
  assert.equal(FEE_ADDRESS.signet, null);
});

test("events: sign, verify, tamper", () => {
  const ev = listingEvent();
  assert.ok(validEvent(ev));
  assert.equal(validEvent({ ...ev, content: "x" }), false);
  assert.equal(validEvent({ ...ev, tags: [...ev.tags, ["x", "y"]] }), false);
});

test("listings: parsed, odd ones dropped, newest wins", () => {
  const L = parseListing(listingEvent());
  assert.equal(L.price, 20_000);
  assert.equal(L.coordinate, `${LISTING_KIND}:${L.pubkey}:${LOCK}`);
  assert.equal(parseListing(listingEvent({ fee: "1" })), null);               // a fee other than the market's
  assert.equal(parseListing(listingEvent({ d: PAYOUT })), null);              // not a P2WSH lock
  assert.equal(parseListing(listingEvent({ offset: "10000" })), null);
  assert.equal(L.kind, "inscription");                                      // no kind tag: the first listings
  const R = parseListing(listingEvent({ kind: "rune", asset: "100:SOMERUNE", rune: "SOMERUNE", amount: "100" }));
  assert.deepEqual([R.kind, R.rune, R.amount], ["rune", "SOMERUNE", "100"]);
  assert.equal(parseListing(listingEvent({ kind: "rune", asset: "100:SOMERUNE", rune: "OTHERRUNE", amount: "100" })), null);
  assert.equal(parseListing(listingEvent({ kind: "rune", asset: "1e2:SOMERUNE", rune: "SOMERUNE", amount: "1e2" })), null);
  assert.equal(parseListing(listingEvent({ kind: "rune", asset: "100:SOMERUNE", rune: "SOMERUNE", amount: "100", offset: "5" })), null);
  const K = parseListing(listingEvent({ kind: "alkane", asset: "5000000000@2:0", alkane: "2:0", amount: "5000000000" }));
  assert.deepEqual([K.kind, K.alkane, K.amount, assetLabel(K)], ["alkane", "2:0", "5000000000", "5000000000 of 2:0"]);
  assert.equal(parseListing(listingEvent({ kind: "alkane", asset: "5@2:0", alkane: "2:1", amount: "5" })), null);
  assert.equal(parseListing(listingEvent({ kind: "alkane", asset: "0@2:0", alkane: "2:0", amount: "0" })), null);
  assert.equal(parseListing(listingEvent({ kind: "alkane", asset: "5@2:0", alkane: "2:0", amount: "5", offset: "1" })), null);
  assert.equal(parseListing(listingEvent({ kind: "brc20" })), null);
  const newer = listingEvent({ status: "sold" }, 1_800_000_100);
  const got = latestListings([listingEvent(), newer]);
  assert.equal(got.length, 1);
  assert.equal(got[0].status, "sold");
});

test("offer: built as the deal layout, refusals", () => {
  const L = parseListing(listingEvent());
  const u = (txid, vout, value) => ({ txid, vout, value, address: PAYOUT });
  const base = { network: "regtest", listing: L, lockOut: { script: "0020" + "00".repeat(32), value: 10_000 },
    newLock: OTHER_LOCK, padding: u("11".repeat(32), 0, 600), payment: u("22".repeat(32), 1, 60_000),
    changeAddress: PAYOUT, feeAddress: OTHER_LOCK, feeRate: 1 };
  const b = buildOffer(base);
  assert.equal(b.receive, 10_600);
  assert.equal(b.landsAt, 600);
  assert.ok(b.minerFee >= b.vsize);
  assert.equal(b.fee + b.change + b.minerFee + L.price, 60_000);
  assert.deepEqual(b.toSign.map((x) => x.index), [0, 2]);
  assert.throws(() => buildOffer({ ...base, feeAddress: null }), /no fee address/);
  assert.throws(() => buildOffer({ ...base, padding: u("11".repeat(32), 0, 20_000) }), /padding/);
  assert.throws(() => buildOffer({ ...base, payment: u("22".repeat(32), 1, 21_000) }), /too small/);
  assert.throws(() => buildOffer({ ...base, newLock: L.lock }), /seller's lock/);
  assert.throws(() => buildOffer({ ...base, lockOut: { ...base.lockOut, value: 9_999 } }), /another value/);
});
