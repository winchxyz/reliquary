// Build the GitHub Pages site into ../site: one bundled script, the stylesheet, two fonts, index.html.
// The landing's terminal shows web/transcript.txt, which is real reliq output (see its first line for where from).
import { build } from "esbuild";
import { createHash } from "node:crypto";
import { copyFileSync, mkdirSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";

const here = dirname(fileURLToPath(import.meta.url));
const out = join(here, "..", "site");
rmSync(out, { recursive: true, force: true });
mkdirSync(join(out, "fonts"), { recursive: true });

const r = await build({
  entryPoints: [join(here, "src", "app.js")],
  bundle: true, minify: true, format: "iife", target: ["es2020"], write: false, legalComments: "eof",
});
const js = r.outputFiles[0].contents;
writeFileSync(join(out, "app.js"), js);
const css = readFileSync(join(here, "src", "style.css"));
writeFileSync(join(out, "style.css"), css);
const v = createHash("sha256").update(js).update(css).digest("hex").slice(0, 10);

const fonts = {
  "GeistMono-Regular.woff2": "node_modules/geist/dist/fonts/geist-mono/GeistMono-Regular.woff2",
  "GeistMono-Medium.woff2": "node_modules/geist/dist/fonts/geist-mono/GeistMono-Medium.woff2",
  "inter-latin-wght-normal.woff2": "node_modules/@fontsource-variable/inter/files/inter-latin-wght-normal.woff2",
};
for (const [name, src] of Object.entries(fonts)) copyFileSync(join(here, src), join(out, "fonts", name));

// transcript: first line "# <note>", then the session; "$ " lines are commands
const esc = (s) => s.replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;");
const [first, ...lines] = readFileSync(join(here, "transcript.txt"), "utf8").replace(/\r/g, "").trimEnd().split("\n");
if (!first.startsWith("# ")) throw new Error("transcript.txt must start with '# <where it is from>'");
const body = lines.map((l) => {
  if (l.startsWith("$ ")) return `<span class="cmd">${esc(l.slice(2))}</span>`;
  if (/^(funded|spent|deposit seen|broadcast|vault \S+ funded)/.test(l)) return `<span class="hl">${esc(l)}</span>`;
  return esc(l);
}).join("\n");

const html = readFileSync(join(here, "index.html"), "utf8")
  .replaceAll("__V__", v)
  .replace("__TRANSCRIPT_NOTE__", esc(first.slice(2)))
  .replace("__TRANSCRIPT__", body);
writeFileSync(join(out, "index.html"), html);
writeFileSync(join(out, ".nojekyll"), "");
console.log(`site/ built (${(js.length / 1024).toFixed(0)} KB script, v ${v})`);
