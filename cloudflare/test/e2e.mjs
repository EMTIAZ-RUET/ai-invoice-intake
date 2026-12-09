// Real browser, real AI: open the site, click "Load sample invoices", wait until all 12 are decided.
// Not part of `npm test` (it spends a little AI credit, about $0.02).
//   BASE=http://127.0.0.1:8788 TOKEN=... node test/e2e.mjs
import puppeteer from "puppeteer-core";

const BASE = process.env.BASE || "http://127.0.0.1:8788";
const TOKEN = process.env.TOKEN || "";
const CHROME = process.env.CHROME || "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome";
const SHOTS = process.env.SHOTS || "";
const EXPECTED = {
  "invoice_01.pdf": "auto_registered", "invoice_02.pdf": "auto_registered", "invoice_03.pdf": "auto_registered",
  "invoice_04.jpg": "auto_registered", "invoice_05.jpg": "auto_registered", "invoice_06.jpg": "auto_registered",
  "invoice_07.jpg": "duplicate", "invoice_08.jpg": "needs_review", "invoice_09.pdf": "needs_review",
  "invoice_10.jpg": "needs_review", "invoice_11.jpg": "auto_registered", "invoice_12.jpg": "auto_registered",
};

const browser = await puppeteer.launch({ executablePath: CHROME, headless: true, args: ["--window-size=1440,1000"] });
const page = await browser.newPage();
await page.setViewport({ width: 1440, height: 1000 });
const errors = [];
page.on("pageerror", (e) => errors.push(String(e)));
page.on("console", (m) => { if (m.type() === "error") errors.push(m.text()); });
await page.evaluateOnNewDocument((t) => { localStorage.setItem("actionToken", t); localStorage.setItem("lang", "en"); }, TOKEN);
await page.goto(BASE + "/", { waitUntil: "networkidle0" });

const started = Date.now();
await page.click("#samples");
let docs = [];
for (;;) {
  await new Promise((r) => setTimeout(r, 5000));
  docs = await page.evaluate(async () => (await fetch("/api/documents")).json());
  const busy = docs.filter((d) => ["uploading", "queued", "processing"].includes(d.status)).length;
  process.stdout.write(`\r${Math.round((Date.now() - started) / 1000)}s: ${docs.length} uploaded, ${busy} still busy   `);
  if (docs.length >= 12 && !busy) break;
  if (Date.now() - started > 12 * 60 * 1000) { console.log("\nTIMEOUT"); break; }
}
console.log();
const got = Object.fromEntries(docs.map((d) => [d.filename, d.status]));
let ok = true;
for (const [f, want] of Object.entries(EXPECTED)) {
  const mark = got[f] === want ? "ok " : "BAD";
  if (got[f] !== want) ok = false;
  console.log(`${mark} ${f.padEnd(16)} ${String(got[f]).padEnd(16)} expected ${want}  ${docs.find((d) => d.filename === f)?.open_issues.map((i) => i.code).join(",") || ""}`);
}
const stats = await page.evaluate(async () => (await fetch("/api/stats")).json());
console.log(`time ${Math.round((Date.now() - started) / 1000)}s · AI cost $${stats.usd_known} · avg ${stats.avg_processing_s}s per invoice`);
if (SHOTS) {
  await page.goto(BASE + "/", { waitUntil: "networkidle0" });
  await page.screenshot({ path: `${SHOTS}/cloud_inbox.png` });
  const d08 = docs.find((d) => d.filename === "invoice_08.jpg");
  if (d08) {
    await page.goto(`${BASE}/#/doc/${d08.id}`, { waitUntil: "networkidle0" });
    await new Promise((r) => setTimeout(r, 1500));
    await page.screenshot({ path: `${SHOTS}/cloud_08.png` });
  }
  const d01 = docs.find((d) => d.filename === "invoice_01.pdf");
  if (d01) {
    await page.goto(`${BASE}/#/doc/${d01.id}`, { waitUntil: "networkidle0" });
    await new Promise((r) => setTimeout(r, 1500));
    await page.screenshot({ path: `${SHOTS}/cloud_01.png` });
  }
}
if (errors.length) console.log("browser errors:", errors.slice(0, 5));
await browser.close();
process.exit(ok ? 0 : 1);
