// Small DOM helpers shared by the deposit, check and market screens.
export const app = document.getElementById("app");
export const sat = (n) => `${Number(n).toLocaleString("en-US")} sat`;

// tiny DOM helper: h("p.cls", "text", child, …); strings become text nodes, never HTML
export function h(spec, ...kids) {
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

export function addressBlock(a) {
  // groups of four, alternating, so it is easy to compare with the terminal
  return h("div.addr", a.match(/.{1,4}/g).map((g) => h("span.grp", g)));
}

export function logView() {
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

export function screen({ steps, at, title, body = [], actions = [] }) {
  app.replaceChildren(
    h("section.screen",
      steps ? h("p.where", steps.map((s, i) => [i ? "  ›  " : "", i === at ? h("span.on", s) : s])) : null,
      h("h1", title),
      body,
      actions.length ? h("div.actions", actions) : null),
  );
  window.scrollTo(0, 0);
}

export function errorBox(msg) {
  return h("div.err-box", msg);
}

