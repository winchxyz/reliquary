// The page: landing (static HTML), #deposit?… (one step per screen), #check?lock=…
import { buildDeposit, checkSigned, finalizeSigned, hopsLeft, spendFee, addressType } from "./deposit.js";
import { services, Chain, Xverse, UniSat } from "./api.js";
import { locate, parseAsset, Refusal } from "./locate.js";
import { WALLETS, walletError } from "./wallets.js";

const app = document.getElementById("app");
const sat = (n) => `${Number(n).toLocaleString("en-US")} sat`;

// tiny DOM helper: h("p.cls", "text", child, …); strings become text nodes, never HTML
function h(spec, ...kids) {
  const [tag, ...cls] = spec.split(".");
  const el = document.createElement(tag || "div");
  if (cls.length) el.className = cls.join(" ");
  for (const k of kids.flat(Infinity)) {
    if (k === null || k === undefined || k === false) continue;
    if (typeof k === "object" && !(k instanceof Node)) {
      for (const [a, v] of Object.entries(k)) {
        if (a.startsWith("on")) el.addEventListener(a.slice(2), v);
        else if (v !== false && v !== null && v !== undefined) el.setAttribute(a, v === true ? "" : v);
      }
    } else {
      el.append(k instanceof Node ? k : document.createTextNode(String(k)));
    }
  }
  return el;
}

function addressBlock(a) {
  // groups of four, alternating, so it is easy to compare with the terminal
  return h("div.addr", a.match(/.{1,4}/g).map((g) => h("span.grp", g)));
}

function logView() {
  const box = h("div.log");
  return {
    el: box,
    add(state, text) {
      const line = h(`div.${state}`, h("span.s"), text);
      box.append(line);
      return line;
    },
  };
}

function screen({ steps, at, title, body = [], actions = [] }) {
  app.replaceChildren(
    h("section.screen",
      steps ? h("p.where", steps.map((s, i) => [i ? "  ›  " : "", i === at ? h("span.on", s) : s])) : null,
      h("h1", title),
      body,
      actions.length ? h("div.actions", actions) : null),
  );
  window.scrollTo(0, 0);
}

function errorBox(msg) {
  return h("div.err-box", msg);
}

// ---------------------------------------------------------------- routing
function parseHash() {
  const raw = location.hash.replace(/^#\/?/, "");
  const [name, q = ""] = raw.split("?");
  return { name, params: Object.fromEntries(new URLSearchParams(q)) };
}

function route() {
  const { name, params } = parseHash();
  if (name === "deposit") return startDeposit(params);
  if (name === "check" && params.lock) return startCheck(params);
  document.body.classList.remove("in-app");
  if (name === "check") document.getElementById("check-form").scrollIntoView();
  else if (name === "how") document.getElementById("how").scrollIntoView();
}

document.getElementById("check-go").addEventListener("submit", (e) => {
  e.preventDefault();
  const lock = new FormData(e.target).get("lock").trim();
  if (lock) location.hash = `check?net=mainnet&lock=${encodeURIComponent(lock)}`;
});
window.addEventListener("hashchange", route);

// ---------------------------------------------------------------- deposit
const STEPS = ["lock", "wallet", "asset", "review", "sign", "sent"];

function readLink(p) {
  const link = { net: p.net || "mainnet", lock: p.lock, asset: p.asset, reserve: Number(p.reserve), rate: Number(p.rate),
    vault: p.vault, api: p.api };
  if (!link.lock || !link.asset || !link.reserve) throw new Refusal("this link is missing the lock, the asset or the reserve. Use the link reliq in printed.");
  if (!["mainnet", "regtest"].includes(link.net)) throw new Refusal(`this page deposits on mainnet only; the link says ${link.net}`);
  let type;
  try {
    type = addressType(link.lock, link.net);
  } catch {
    throw new Refusal(`${link.lock} is not a ${link.net} address`);
  }
  if (type !== "p2wsh") throw new Refusal("a PQSB lock is a P2WSH address (bc1q…, 62 characters); this one is not");
  parseAsset(link.asset);
  if (!Number.isInteger(link.reserve) || link.reserve < 1000) throw new Refusal("the reserve in the link is not a sat amount");
  return link;
}

function startDeposit(p) {
  document.body.classList.add("in-app");
  let link;
  try {
    link = readLink(p);
  } catch (e) {
    return screen({ title: "This link does not work", body: [errorBox(e.message)],
      actions: [h("a.btn", { href: "#" }, "back")] });
  }
  const svc = services(link.net, link.api);
  const ctx = { link, chain: new Chain(svc), xverse: new Xverse(svc), unisat: new UniSat(svc) };
  stepLock(ctx);
}

function stepLock(ctx) {
  const { link } = ctx;
  const a = parseAsset(link.asset);
  screen({
    steps: STEPS, at: 0,
    title: "Is this the lock reliq made?",
    body: [
      h("p", "Compare it with the lock address in your terminal, all of it. A link can be edited; your terminal cannot."),
      addressBlock(link.lock),
      h("dl.kv",
        h("dt", "asset"), h("dd", a.kind === "inscription" ? `inscription ${a.id}` : `${a.amount} ${a.rune}`),
        h("dt", "reserve"), h("dd", `${sat(link.reserve)}, the lock output's value`),
        link.vault ? [h("dt", "vault"), h("dd", link.vault)] : null,
        h("dt", "network"), h("dd", link.net)),
      h("p", { style: "color:var(--dim)" }, "After this deposit, never send anything else to this address. A lock signs one spend; anything extra is stranded."),
    ],
    actions: [
      h("button.primary", { onclick: () => stepWallet(ctx) }, "it matches"),
      h("a.btn", { href: "#" }, "it does not"),
    ],
  });
}

function stepWallet(ctx, error) {
  const choices = Object.entries(WALLETS).map(([id, w]) =>
    w.installed()
      ? h("button", { onclick: () => connect(ctx, id) }, w.name, h("small", "installed"))
      : h("a.btn", { href: w.url, target: "_blank", rel: "noopener" }, w.name, h("small", "not found: install it")));
  screen({
    steps: STEPS, at: 1,
    title: "Connect the wallet that holds the asset",
    body: [
      h("p", "The page asks for your addresses and public keys only. Your wallet shows you the transaction before it signs anything."),
      h("div.wallets", choices),
      error ? errorBox(error) : null,
    ],
    actions: [h("button", { onclick: () => stepLock(ctx) }, "back")],
  });
}

async function connect(ctx, id) {
  const w = WALLETS[id];
  try {
    ctx.wallet = await w.connect(ctx.link.net);
    ctx.walletId = id;
    for (const a of [ctx.wallet.ordinals.address, ctx.wallet.payment.address]) {
      try {
        addressType(a, ctx.link.net);
      } catch {
        throw new Error(`${w.name} gave ${a}, which is not a ${ctx.link.net} address: switch the wallet to Bitcoin ${ctx.link.net} and try again`);
      }
    }
  } catch (e) {
    return stepWallet(ctx, walletError(e));
  }
  stepAsset(ctx);
}

async function stepAsset(ctx) {
  const log = logView();
  const w = ctx.wallet;
  screen({
    steps: STEPS, at: 2,
    title: "Finding the asset",
    body: [
      h("dl.kv",
        h("dt", "wallet"), h("dd", WALLETS[ctx.walletId].name),
        h("dt", "ordinals"), h("dd", w.ordinals.address),
        w.payment.address !== w.ordinals.address ? [h("dt", "payment"), h("dd", w.payment.address)] : null),
      log.el,
    ],
  });
  const busy = log.add("busy", "asking the chain and the indexers …");
  try {
    const r = await locate({
      network: ctx.link.net, link: ctx.link, wallet: w, chain: ctx.chain, xverse: ctx.xverse, unisat: ctx.unisat,
      log: (s, t) => log.add(s, t),
    });
    busy.remove();
    ctx.located = r;
    let fees = null;
    try {
      fees = await ctx.chain.fees();
    } catch {
      /* the review screen asks for a rate */
    }
    ctx.fees = fees;
    log.add("ok", "ready");
    setTimeout(() => stepReview(ctx), 700);
  } catch (e) {
    busy.remove();
    log.add("err", e.message);
    app.querySelector(".screen").append(h("div.actions",
      h("button", { onclick: () => stepAsset(ctx) }, "try again"),
      h("button", { onclick: () => stepWallet(ctx) }, "other wallet")));
  }
}

function stepReview(ctx, rateIn) {
  const { link, located } = ctx;
  const suggested = Math.max(1, Math.ceil(ctx.fees?.fastestFee || link.rate || 1));
  const rate = rateIn ?? suggested;
  let built = null;
  let error = null;
  try {
    built = buildDeposit({ ...located.opts, feeRate: rate });
  } catch (e) {
    error = e.message;
  }
  const offset = located.summary.offset ?? 0;
  const rateInput = h("input", { type: "number", min: 1, step: 1, value: rate, style: "max-width:120px" });
  rateInput.addEventListener("change", () => {
    const v = Math.max(1, Math.round(Number(rateInput.value) || 1));
    stepReview(ctx, v);
  });
  const rows = built ? [
    ...built.inputs.map((i) => h("tr", h("td", `in ${i.index}`),
      h("td.a", `${i.txid.slice(0, 16)}…:${i.vout}`, h("span.t", i.index < assetCount(located) ? "asset" : "payment")),
      h("td.v", sat(i.value)))),
    ...built.outputs.map((o, n) => h(n === 0 ? "tr.lock" : "tr", h("td", `out ${n}`),
      h("td.a", o.opReturn ? "OP_RETURN runestone" : o.address, h("span.t", ROLE[o.role] || "")),
      h("td.v", o.opReturn ? "" : sat(o.value)))),
    h("tr", h("td", "fee"), h("td.a", `${built.vsize} vB × ${rate} sat/vB`), h("td.v", sat(built.fee))),
  ] : [];
  screen({
    steps: STEPS, at: 3,
    title: "Review the deposit",
    body: [
      h("dl.kv",
        h("dt", "asset"), h("dd", located.summary.label),
        h("dt", "into"), h("dd", link.lock),
        h("dt", "reserve"), h("dd", `${sat(link.reserve)} · ${hopsLeft(link.reserve, offset, rate)} moves at ${rate} sat/vB (${sat(spendFee(rate))} each)`),
        h("dt", "fee rate"), h("dd", h("span.row", { style: "align-items:center" }, rateInput,
          h("span", { style: "color:var(--faint)" }, ctx.fees ? `sat/vB · next block now: ${ctx.fees.fastestFee}` : "sat/vB")))),
      built ? h("table.tx", rows) : errorBox(error),
      h("p", { style: "color:var(--faint);font:12.5px var(--mono);margin-top:14px" },
        ...located.findings.map(([s, t]) => [s === "warn" ? "! " : "✓ ", t, h("br")])),
    ],
    actions: [
      h("button.primary", { disabled: !built, onclick: () => stepSign(ctx, built, rate) }, `sign in ${WALLETS[ctx.walletId].name}`),
      h("button", { onclick: () => stepAsset(ctx) }, "back"),
    ],
  });
}

const ROLE = { lock: "the lock", "rune-change": "rest of the rune, back to you", change: "change", runestone: "" };

function assetCount(located) {
  return located.opts.kind === "inscription" ? 1 : located.opts.asset.utxos.length;
}

async function stepSign(ctx, built, rate) {
  const log = logView();
  screen({
    steps: STEPS, at: 4,
    title: `Sign in ${WALLETS[ctx.walletId].name}`,
    body: [h("p", "Check in the wallet that the first output goes to the lock address, then sign."), log.el],
  });
  const inputs = built.inputs.map((i) => ({ index: i.index, address: i.address }));
  let raw;
  try {
    log.add("busy", "waiting for the wallet …");
    const signed = await WALLETS[ctx.walletId].sign(built.psbtBase64, inputs);
    const tx = checkSigned(signed, { lock: ctx.link.lock, reserve: ctx.link.reserve, psbt: built.psbtBase64 }, ctx.link.net);
    raw = finalizeSigned(tx);
    log.add("ok", "signed; inputs and outputs are exactly as built");
  } catch (e) {
    log.add("err", walletError(e));
    app.querySelector(".screen").append(h("div.actions",
      h("button", { onclick: () => stepReview(ctx, rate) }, "back to review")));
    return;
  }
  try {
    // last look: the lock must still be untouched
    if (await ctx.chain.txCount(ctx.link.lock)) throw new Error("the lock address was used meanwhile; not broadcasting");
    log.add("busy", "broadcasting …");
    const txid = await ctx.chain.broadcast(raw.hex);
    stepSent(ctx, txid || raw.txid);
  } catch (e) {
    log.add("err", e.message);
    app.querySelector(".screen").append(h("div.actions",
      h("button", { onclick: () => stepReview(ctx, rate) }, "back to review")));
  }
}

function stepSent(ctx, txid) {
  const url = ctx.chain.txUrl(txid);
  screen({
    steps: STEPS, at: 5,
    title: "Sent. Go back to your terminal.",
    body: [
      h("p.status", "deposit broadcast"),
      h("dl.kv",
        h("dt", "txid"), h("dd", url ? h("a", { href: url, target: "_blank", rel: "noopener" }, txid) : txid),
        h("dt", "lock"), h("dd", ctx.link.lock)),
      h("p", "reliq is watching the lock. It waits for the confirmation, checks with the indexers that the asset is in the lock, and marks the vault funded."),
      h("p", { style: "color:var(--dim)" }, "If you closed it: ", h("code", `reliq in --resume ${ctx.link.vault || "<vault>"}`)),
    ],
    actions: [h("a.btn", { href: `#check?net=${ctx.link.net}&lock=${ctx.link.lock}${ctx.link.api ? `&api=${encodeURIComponent(ctx.link.api)}` : ""}` }, "check the lock")],
  });
}

// ---------------------------------------------------------------- check a lock
async function startCheck(p) {
  document.body.classList.add("in-app");
  const net = p.net || "mainnet";
  const lock = (p.lock || "").trim();
  const log = logView();
  screen({ title: "Lock", body: [addressBlock(lock), log.el] });
  try {
    if (addressType(lock, net) !== "p2wsh") throw new Error("a PQSB lock is a P2WSH address (bc1q…, 62 characters); this one is not");
    const svc = services(net, p.api);
    const chain = new Chain(svc);
    const xverse = new Xverse(svc);
    const busy = log.add("busy", "reading the chain …");
    const [utxos, used, fees] = await Promise.all([chain.utxos(lock), chain.txCount(lock), chain.fees().catch(() => null)]);
    let held = [];
    try {
      held = await xverse.utxos(lock);
    } catch (e) {
      log.add("warn", `indexer: ${e.message}`);
    }
    busy.remove();
    const rate = Math.max(1, Math.ceil(fees?.fastestFee || 1));
    const url = chain.addressUrl(lock);
    if (!utxos.length) {
      if (!used) log.add("info", "unused: nothing has been sent here yet");
      else log.add("info", "empty: the lock has been spent. It signs one spend only; do not send anything here.");
    } else {
      for (const u of utxos) {
        const x = held.find((y) => y.txid === u.txid && y.vout === u.vout);
        const off = x?.inscriptions.length ? Math.min(...x.inscriptions.map((i) => i.offset)) : 0;
        const what = !x ? "contents unknown (indexer)" :
          [...x.inscriptions.map((i) => `inscription ${i.id} at offset ${i.offset}`),
            ...x.runes.map((r) => `${r.amount} base units of ${r.key}`)].join(", ") || "plain bitcoin";
        log.add(u.status?.confirmed ? "ok" : "warn",
          `${u.txid.slice(0, 16)}…:${u.vout} · ${sat(u.value)} · ${what}` + (u.status?.confirmed ? "" : " · unconfirmed"));
        if (utxos.length === 1) {
          log.add("info", `the reserve pays ${hopsLeft(u.value, off, rate)} more move(s) at ${rate} sat/vB (${sat(spendFee(rate))} each)`);
        }
      }
      if (utxos.length > 1) {
        log.add("err", `${utxos.length} outputs at one lock. A lock signs one spend: reliq moves the deposit it recorded; the rest stays here for good.`);
      }
    }
    if (url) app.querySelector(".screen").append(h("div.actions", h("a.btn", { href: url, target: "_blank", rel: "noopener" }, "open in mempool.space")));
  } catch (e) {
    log.add("err", e.message);
  }
}

route();
