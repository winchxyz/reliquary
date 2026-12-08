// The app shares the page's look: copy the site's stylesheet and fonts into ui/ before a build.
import { cpSync, mkdirSync } from "node:fs";
mkdirSync("ui/fonts", { recursive: true });
cpSync("../web/src/style.css", "ui/site.css");
cpSync("../site/fonts", "ui/fonts", { recursive: true });
console.log("ui/ synced with the site's style and fonts");
