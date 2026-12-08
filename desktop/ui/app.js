// Reliquary desktop: screens over reliq. Every action is one reliq command; the app shows its output as it runs.
// Passphrases go from the field straight to reliq's stdin (src-tauri/src/main.rs) and are not kept anywhere.
const { invoke } = window.__TAURI__.core;
const { listen } = window.__TAURI__.event;
const { open: openFile } = window.__TAURI__.dialog;
const { openUrl } = window.__TAURI__.opener;

const SITE = "https://winchxyz.github.io/reliquary/";
const THUMB = "https://ord.xverse.app/thumbnail/";
const app = document.getElementById("app");

// ---------------------------------------------------------------- DOM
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
    } else el.append(k instanceof Node ? k : document.createTextNode(String(k)));
  }
  return el;
}

function screen(title, body, actions = []) {
  app.replaceChildren(h("section.screen", h("h1", title), body, actions.length ? h("div.actions", actions) : null));
}

const short = (s) => (s && s.length > 22 ? `${s.slice(0, 12)}…${s.slice(-8)}` : s || "-");
const sat = (n) => `${Number(n).toLocaleString("en-US")} sat`;
const field = (label, attrs) => {
  const input = h("input", attrs);
  return [h("label", label, input), input];
};
const back = () => h("button", { onclick: home }, "back to vaults");

// ---------------------------------------------------------------- reliq
let jobs = 0;
const running = new Map();
listen("reliq-line", (e) => running.get(e.payload.job)?.line(e.payload));
listen("reliq-exit", (e) => {
  const r = running.get(e.payload.job);
  running.delete(e.payload.job);
  r?.exit(e.payload.code);
});

async function capture(args) {
  return invoke("reliq_capture", { args });
}

// Runs a command with its output on screen; `input` holds the answers to its prompts, one per line.
function run(title, args, input, after) {
  const out = h("div.out");
  const status = h("p.t", "running …");
  screen(title, [status, out]);
  const job = `j${++jobs}`;
  running.set(job, {
    line: ({ stream, line }) => {
      if (/^WARNING: mainnet|^A lost lock file or passphrase/.test(line)) return;      // shown once, on the consent screen
      out.append(h(stream === "err" && line.startsWith("refused:") ? "div.err" : "div", line));
      out.scrollTop = out.scrollHeight;
    },
    exit: (code) => {
      status.textContent = code === 0 ? "done" : "reliq stopped: nothing past the last line was done";
      app.querySelector(".screen").append(h("div.actions", after && code === 0 ? after() : null, back()));
    },
  });
  invoke("reliq_run", { job, args, input: input || "" }).catch((e) => {
    running.delete(job);
    status.textContent = String(e);
    app.querySelector(".screen").append(h("div.actions", back()));
  });
}

// mainnet commands need --mainnet-i-understand: the app asks once
function net(v, args) {
  return v.network === "mainnet" ? [...args, "--mainnet-i-understand"] : args;
}
function consent(next) {
  if (localStorage.getItem("mainnet-ok") === "1") return next();
  screen("Before you use mainnet", [
    h("p", "Reliquary and PQSB are unaudited, experimental software. A lost lock file or passphrase loses the asset permanently: nobody can reset it. Use only assets you can afford to lose."),
  ], [h("button.primary", { onclick: () => { localStorage.setItem("mainnet-ok", "1"); next(); } }, "I understand"), back()]);
}
const guarded = (v, fn) => () => (v.network === "mainnet" ? consent(fn) : fn());

// ---------------------------------------------------------------- vaults
async function home() {
  screen("Your vaults", h("p.t", "reading reliq …"));
  let r;
  try {
    r = await capture(["list", "--json"]);
  } catch (e) {
    return setup(String(e));
  }
  if (r.code !== 0) return setup(r.stderr || r.stdout);
  let data;
  try {
    data = JSON.parse(r.stdout.trim().split("\n").pop());
  } catch {
    return setup("reliq answered, but not with the list this app needs: update reliq (git pull in its folder)");
  }
  const shown = data.vaults.filter((v) => v.state !== "created").reverse();
  screen("Your vaults", [
    h("p.t", `${data.home} · ${shown.length} vault(s)`),
    shown.length ? h("div.vaults", shown.map(card)) : h("p.empty", "No vaults yet. Buy one on the market, or import a vault file."),
  ], [h("button", { onclick: home }, "refresh")]);
}

function assetRow(a) {
  if (a?.kind === "rune") return [h("dt", "runes"), h("dd", `${a.amount} ${a.rune}`)];
  if (a?.kind === "btc") return [h("dt", "bitcoin"), h("dd", "plain bitcoin, the whole output")];
  if (a?.kind === "alkane") return [h("dt", "alkane"), h("dd", `${a.amount} of ${a.id}`)];
  return [h("dt", "inscription"), h("dd", a?.id || "-")];
}

function card(v) {
  const id = v.asset?.id;
  const L = v.listing;
  const listed = L && L.status === "active";
  const acts = [];
  if (v.state === "funded" && listed) {
    acts.push(h("button.primary", { onclick: guarded(v, () => offers(v)) }, "offers"),
      h("button", { onclick: guarded(v, () => run("Withdraw the listing", net(v, ["market", "unlist", v.id]))) }, "unlist"));
  } else if (v.state === "funded") {
    if (v.asset?.kind !== "btc") acts.push(h("button.primary", { onclick: guarded(v, () => sell(v)) }, "sell"));
    acts.push(h("button", { onclick: guarded(v, () => moveOut(v)) }, "move out"));
  } else if (v.state === "backed-up" && v.deposit === "deal") {
    acts.push(h("button.primary", { onclick: guarded(v, () => run("Waiting for the deal",
      net(v, ["market", "buy", "--resume", v.id]), "copied\n")) }, "wait for the deal"));
  } else if (v.state === "spent-pending" || v.state === "funding") {
    acts.push(h("button.primary", { onclick: guarded(v, () => finish(v)) }, "finish"));
  }
  return h("div.vault",
    h("div.thumb", v.network === "mainnet" && id ? h("img", { src: THUMB + id, alt: "", loading: "lazy",
      referrerpolicy: "no-referrer", onerror: (e) => e.target.remove() }) : null),
    h("div",
      h("dl.kv",
        ...assetRow(v.asset),
        h("dt", "state"), h("dd", `${v.state}${listed ? ` · listed for ${sat(L.price)}` : ""} · ${v.network} · level ${v.level ?? "?"}`),
        h("dt", "lock"), h("dd", v.address || "-"),
        v.value ? [h("dt", "value"), h("dd", v.asset?.kind === "inscription"
          ? `${sat(v.value)}, inscription at offset ${v.offset ?? 0}` : sat(v.value))] : null,
        h("dt", "vault"), h("dd", v.id)),
      acts.length ? h("div.actions", acts) : null));
}

function finish(v) {
  if (v.state === "spent-pending" && v.listing) return run("Finishing the sale", net(v, ["market", "accept", v.id]));
  if (v.deposit === "deal") return run("Finishing the purchase", net(v, ["market", "buy", "--resume", v.id]), "copied\n");
  return run("Finishing the move", net(v, ["out", v.id]));
}

// ---------------------------------------------------------------- sell, offers, accept
function sell(v, error) {
  const [lp, price] = field("price in sat (at least 1,000; the buyer also pays 1% market fee)", { type: "number", min: 1000, step: 1 });
  const [la, payout] = field("pay the price to (an ordinary address of yours)", { type: "text", spellcheck: "false" });
  screen("Sell", [
    h("p", "The listing goes to public Nostr relays. Buyers send offers; nothing moves until you accept one."),
    error ? h("p.t", error) : null,
    h("div.fields", lp, la),
  ], [h("button.primary", { onclick: () => {
    if (!(Number(price.value) >= 1000)) return sell(v, "the price must be at least 1,000 sat");
    if (!payout.value.trim()) return sell(v, "give the address the price is paid to");
    run("Listing", net(v, ["market", "sell", v.id, "--price", String(Math.floor(Number(price.value))), "--payout", payout.value.trim()]));
  } }, "list it"), back()]);
}

async function offers(v) {
  screen("Offers", h("p.t", "reading the relays and checking every offer against the chain …"));
  const r = await capture(net(v, ["market", "offers", v.id, "--json"]));
  let d;
  try {
    d = JSON.parse(r.stdout.trim().split("\n").pop());
  } catch {
    return screen("Offers", h("div.out", h("div.err", r.stderr || r.stdout || "no answer")), [back()]);
  }
  const rows = d.offers.map((o) => h(o.ok ? "div.offer" : "div.offer.bad",
    h("dl.kv",
      h("dt", "offer"), h("dd", o.id),
      o.ok ? [h("dt", "to"), h("dd", o.buyer), h("dt", "miner fee"), h("dd", `${sat(o.miner_fee)} (${o.rate} sat/vB)`)]
        : [h("dt", "refused"), h("dd", o.why)]),
    o.ok ? h("button.primary", { onclick: () => accept(v, o) }, "accept this offer") : null));
  screen("Offers", [
    h("p", `Listed for ${sat(d.listing?.price ?? 0)}. Every offer is checked against the chain; only those that pay you the price, pay the market fee and move the inscription into the buyer's lock pass.`),
    rows.length ? rows : h("p.empty", "No offers yet."),
  ], [h("button", { onclick: () => offers(v) }, "refresh"), back()]);
}

function accept(v, o, error) {
  const [lp, pass] = field(`passphrase of vault ${v.id}`, { type: "password", autocomplete: "off" });
  screen("Accept the offer", [
    h("dl.kv", h("dt", "offer"), h("dd", o.id), h("dt", "inscription to"), h("dd", o.buyer),
      h("dt", "price"), h("dd", sat(v.listing.price)), h("dt", "miner fee"), h("dd", `${sat(o.miner_fee)}, paid by the buyer`)),
    h("p", "The lock signs this deal and nothing else, ever: a PQSB lock signs once. reliq checks the offer again right before it signs, then broadcasts it and waits for it to confirm. The search for the signature takes a minute or two."),
    error ? h("p.t", error) : null,
    h("div.fields", lp),
  ], [h("button.primary", { onclick: () => {
    if (!pass.value) return accept(v, o, "the passphrase is needed to sign");
    const input = `sell\n${pass.value}\n`;
    pass.value = "";
    run("Selling", net(v, ["market", "accept", v.id, o.id]), input);
  } }, "sign and sell"), back()]);
}

// ---------------------------------------------------------------- move out
function moveOut(v, error) {
  const [la, to] = field("send the inscription to (a segwit address: bc1q… or bc1p…)", { type: "text", spellcheck: "false" });
  const [lp, pass] = field(`passphrase of vault ${v.id}`, { type: "password", autocomplete: "off" });
  screen("Move out", [
    h("p", "The lock signs one spend, to this address. Once it is out of the lock, the inscription is an ordinary one again."),
    error ? h("p.t", error) : null,
    h("div.fields", la, lp),
  ], [h("button.primary", { onclick: () => {
    if (!to.value.trim()) return moveOut(v, "give the address");
    if (!pass.value) return moveOut(v, "the passphrase is needed to sign");
    const input = `${pass.value}\n`;
    pass.value = "";
    run("Moving out", net(v, ["out", v.id, "--to", to.value.trim()]), input);
  } }, "sign and send"), back()]);
}

// ---------------------------------------------------------------- import
async function importVault(error) {
  screen("Import a vault file", [
    h("p", "A vault file is what the market page saves when you buy there: your lock, encrypted with your passphrase. Importing it lets reliq move the inscription later."),
    error ? h("p.t", error) : null,
  ], [h("button.primary", { onclick: async () => {
    const path = await openFile({ multiple: false, filters: [{ name: "Reliquary vault file", extensions: ["json"] }] });
    if (path) importPass(path);
  } }, "choose the file"), back()]);
}

function importPass(path, error) {
  const [lp, pass] = field("the passphrase you chose on the page", { type: "password", autocomplete: "off" });
  screen("Import a vault file", [h("dl.kv", h("dt", "file"), h("dd", path)), error ? h("p.t", error) : null, h("div.fields", lp)],
    [h("button.primary", { onclick: async () => {
      if (!pass.value) return importPass(path, "the passphrase is needed to check the file");
      const input = `${pass.value}\n`;
      pass.value = "";
      const wslPath = await invoke("reliq_path", { path });
      const go = () => run("Importing", ["import", wslPath, "--mainnet-i-understand"], input,
        () => h("button.primary", { onclick: home }, "see it in your vaults"));
      consent(go);
    } }, "import"), back()]);
}

// ---------------------------------------------------------------- setup
function setup(why) {
  screen("reliq is not set up here", [
    h("p", "This app is a window over reliq, which signs with PQSB on this computer. On Windows it runs in WSL (Ubuntu)."),
    h("div.out", h("div.err", why.trim().split("\n").slice(-3).join("\n"))),
    h("ol.steps",
      h("li", h("div", h("b", "Install WSL with Ubuntu"), h("p", "In PowerShell: wsl --install -d Ubuntu"))),
      h("li", h("div", h("b", "Install reliq and PQSB in Ubuntu"), h("p", "Follow the Install section of the README: reliq, PQSB with its solver and verifier, and the PQSB fork for the market."))),
      h("li", h("div", h("b", "Check it"), h("p", "In Ubuntu: reliq list")))),
  ], [h("button.primary", { onclick: () => openUrl("https://github.com/winchxyz/reliquary#install") }, "open the README"),
    h("button", { onclick: home }, "try again")]);
}

// ---------------------------------------------------------------- nav
document.querySelectorAll("[data-go]").forEach((a) => a.addEventListener("click", (e) => {
  e.preventDefault();
  const to = a.dataset.go;
  if (to === "import") importVault();
  else if (to === "market") openUrl(`${SITE}#market`);
  else home();
}));
home();
