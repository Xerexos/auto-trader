// Copies the dashboard (autotrader/web/static) into www/ so the Android app bundles it.
import { cpSync, rmSync, mkdirSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { dirname, join } from "node:path";

const here = dirname(fileURLToPath(import.meta.url));
const src = join(here, "..", "..", "autotrader", "web", "static");
const dest = join(here, "..", "www");
rmSync(dest, { recursive: true, force: true });
mkdirSync(dest, { recursive: true });
// the service worker is for the browser version only
cpSync(src, dest, { recursive: true, filter: (p) => !p.endsWith("sw.js") });
console.log(`Copied ${src} -> ${dest}`);
