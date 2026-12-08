// Drive the market's buy page in Chromium with a stand-in wallet, for tests/test_market.py.
//
//   node e2e-market.mjs <#buy url> <JSON: { wallet: "unisat"|"xverse", api, ordinals, payment, shots }>
//
// Two phases, one process: make the offer (prints { offer: "sent" }), then wait on the same page until it shows the
// seller's acceptance (prints { accepted: txid }). The stand-in wallet is the one of e2e-drive.mjs: it signs through
// the test stand's /wallet/sign, which signs SIGHASH_SINGLE when the PSBT asks for it.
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

const shot = async (name) => opt.shots && page.screenshot({ path: join(opt.shots, `market-${opt.wallet}-${name}.png`), fullPage: true });
const err = page.locator(".log .err, .err-box");
async function until(locator, timeout) {
  await Promise.race([locator.waitFor({ timeout }), err.first().waitFor({ timeout })]);
  if (await err.count()) throw new Error("page refused: " + (await err.first().textContent()));
}
try {
  await page.goto(url);
  if (opt.makeLock) {
    // no reliq: the page makes the lock, the vault file is downloaded to opt.makeLock.out
    await until(page.getByText("A new post-quantum lock for it"), 60000);
    await shot("1-make");
    await page.getByPlaceholder("passphrase, 8 characters or more").fill(opt.makeLock.passphrase);
    await page.getByPlaceholder("the same again").fill(opt.makeLock.passphrase);
    await page.getByRole("button", { name: "make my lock" }).click();
    await until(page.getByText("Save your lock file"), 120000);
    await shot("1-save");
    const [dl] = await Promise.all([page.waitForEvent("download"), page.getByRole("button", { name: /^download / }).click()]);
    await dl.saveAs(opt.makeLock.out);
    await page.getByLabel(/I saved the file/).check();
    await page.getByRole("button", { name: "continue" }).click();
  } else {
    await until(page.getByText("Is this your new lock?"), 60000);
    await shot("1-lock");
    await page.getByRole("button", { name: "it matches" }).click();
  }
  await page.getByRole("button", { name: opt.wallet === "unisat" ? /UniSat/ : /Xverse/ }).click();
  await until(page.getByText("Review the offer"), 120000);
  await shot("2-review");
  await page.getByRole("button", { name: /^sign in/ }).click();
  await until(page.getByText("Offer sent. The seller decides."), 60000);
  await shot("3-sent");
  console.log(JSON.stringify({ offer: "sent", errors }));
  const ok = page.locator(".log .ok", { hasText: "the seller accepted" });
  await until(ok, 900000);
  await shot("4-accepted");
  const txid = (await ok.textContent()).match(/[0-9a-f]{64}/)[0];
  console.log(JSON.stringify({ accepted: txid, errors }));
} catch (e) {
  await shot("error").catch(() => {});
  console.log(JSON.stringify({ error: e.message, errors }));
  process.exitCode = 1;
} finally {
  await browser.close();
}
