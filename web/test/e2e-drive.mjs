// Drive the deposit page in Chromium with a stand-in wallet, for tests/test_page_e2e.py.
//
//   node e2e-drive.mjs <page url> <JSON: { wallet: "unisat"|"xverse", api, ordinals, payment, shots }>
//
// The stand-in wallet answers like UniSat or Xverse; it signs through the test stand's /wallet/sign
// (Bitcoin Core's walletprocesspsbt on the stand's ord wallet). Prints one JSON line: { txid } or { error }.
// Needs playwright-core and a Playwright Chromium: PLAYWRIGHT_CORE (path to playwright-core's index.mjs) and
// optionally CHROMIUM (path to chrome.exe / chrome).
import { pathToFileURL } from "node:url";
import { existsSync, readdirSync } from "node:fs";
import { join } from "node:path";

const [url, raw] = process.argv.slice(2);
const opt = JSON.parse(raw);
const pw = await import(pathToFileURL(opt.playwright || process.env.PLAYWRIGHT_CORE).href);

function chromium() {
  if (opt.chromium || process.env.CHROMIUM) return opt.chromium || process.env.CHROMIUM;
  const base = join(process.env.LOCALAPPDATA || "", "ms-playwright");
  const dirs = existsSync(base) ? readdirSync(base).filter((d) => /^chromium-\d+$/.test(d)).sort().reverse() : [];
  for (const d of dirs) {
    const p = join(base, d, "chrome-win64", "chrome.exe");
    if (existsSync(p)) return p;
  }
  return undefined;
}

const browser = await pw.chromium.launch({ executablePath: chromium(), headless: true });
const page = await browser.newPage({ viewport: { width: 1100, height: 900 } });
const errors = [];
page.on("pageerror", (e) => errors.push(e.message));

await page.addInitScript((o) => {
  const sign = async (b64) => {
    const r = await fetch(o.api + "/wallet/sign", { method: "POST", body: b64 });
    const d = await r.json();
    if (d.error) throw new Error(d.error);
    return d.psbt;
  };
  const acct = async (a) => (await (await fetch(`${o.api}/wallet/account/${a}`)).json());
  const b64ToHex = (b) => Array.from(atob(b), (c) => c.charCodeAt(0).toString(16).padStart(2, "0")).join("");
  const hexToB64 = (h) => btoa(String.fromCharCode(...h.match(/../g).map((x) => parseInt(x, 16))));
  if (o.wallet === "unisat") {
    window.unisat = {
      requestAccounts: async () => [o.ordinals],
      getAccounts: async () => [o.ordinals],
      getPublicKey: async () => (await acct(o.ordinals)).publicKey,
      signPsbt: async (hex) => b64ToHex(await sign(hexToB64(hex))),
    };
  } else {
    window.XverseProviders = {
      BitcoinProvider: {
        request: async (method, params) => {
          if (method === "getAccounts") {
            const pay = await acct(o.payment);
            const ord = await acct(o.ordinals);
            return { result: [
              { address: o.payment, publicKey: pay.publicKey, purpose: "payment", addressType: "p2tr" },
              { address: o.ordinals, publicKey: ord.publicKey, purpose: "ordinals", addressType: "p2tr" },
            ] };
          }
          if (method === "signPsbt") return { result: { psbt: await sign(params.psbt) } };
          return { error: { message: `stand-in wallet: ${method} not supported` } };
        },
      },
    };
  }
}, opt);

const shot = async (name) => opt.shots && page.screenshot({ path: join(opt.shots, `${opt.wallet}-${name}.png`), fullPage: true });
try {
  await page.goto(url);
  await page.getByText("Is this the lock reliq made?").waitFor();
  await shot("1-lock");
  await page.getByRole("button", { name: "it matches" }).click();
  await page.getByRole("button", { name: opt.wallet === "unisat" ? /UniSat/ : /Xverse/ }).click();
  const review = page.getByText("Review the deposit");
  const err = page.locator(".log .err");
  await Promise.race([review.waitFor({ timeout: 120000 }), err.waitFor({ timeout: 120000 })]);
  if (await err.count()) throw new Error("page refused: " + (await err.first().textContent()));
  await shot("2-review");
  await page.getByRole("button", { name: /^sign in/ }).click();
  const sent = page.getByText("Sent. Go back to your terminal.");
  await Promise.race([sent.waitFor({ timeout: 60000 }), err.waitFor({ timeout: 60000 })]);
  if (await err.count()) throw new Error("page refused: " + (await err.first().textContent()));
  await shot("3-sent");
  const txid = (await page.locator("dl.kv dd").first().textContent()).trim();
  console.log(JSON.stringify({ txid, errors }));
} catch (e) {
  await shot("error").catch(() => {});
  console.log(JSON.stringify({ error: e.message, errors }));
  process.exitCode = 1;
} finally {
  await browser.close();
}
