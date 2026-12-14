// The Cloudflare service end to end: upload -> queue -> AI reading -> checks -> register / review / duplicate,
// approvals, retries, the password, and two copies arriving at the same time.
// D1 is replaced by Node's built-in SQLite; the AI is replaced by the cached real answers from the benchmark.
import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { DatabaseSync } from "node:sqlite";
import { IntakeService } from "../src/server/service.js";
import app from "../src/server/app.js";

const F = JSON.parse(readFileSync(new URL("./fixtures/parity.json", import.meta.url), "utf8"));
const CLEAN = Object.fromEntries(F.runs.find((r) => r.variant === "clean").steps.map((s) => [s.doc.filename, s.doc]));
const FILES = Object.keys(CLEAN).sort();

class Stmt {
  constructor(db, sql, args = []) { Object.assign(this, { db, sql, args }); }
  bind(...args) { return new Stmt(this.db, this.sql, args); }
  async first() { return this.db.prepare(this.sql).get(...this.args) ?? null; }
  async all() { return { results: this.db.prepare(this.sql).all(...this.args) }; }
  async run() { return { meta: { changes: this.db.prepare(this.sql).run(...this.args).changes } }; }
}
class FakeD1 {
  constructor() { this.db = new DatabaseSync(":memory:"); }
  prepare(sql) { return new Stmt(this.db, sql); }
  async batch(stmts) {
    this.db.exec("BEGIN");
    try { const out = []; for (const s of stmts) out.push(await s.run()); this.db.exec("COMMIT"); return out; }
    catch (e) { this.db.exec("ROLLBACK"); throw e; }
  }
}

/** The AI: answers with the cached real model output for the file whose page it is shown. */
function fakeChat(calls, failFor = new Set()) {
  return async (model, messages) => {
    const url = messages[0].content[1].image_url.url;
    const fname = atob(url.split(",")[1]).replace(/^PAGE:/, "").replace(/#.*$/, "");
    calls.push([fname, model]);
    if (failFor.has(fname)) throw Object.assign(new Error("HTTP 503: busy"), { name: "LLMError" });
    const row = F.raws[`clean|${fname}|${model}`];
    return { content: JSON.stringify(row.raw), usage: { model, tokens_in: 1000, tokens_out: 500, latency_s: 1.5, usd: model.includes("deepseek") ? null : 0.001 } };
  };
}

function setup(env = {}, failFor) {
  const calls = [];
  const fullEnv = { DB: new FakeD1(), LLM_API_KEY: "test", LLM_BASE_URL: "https://ai.example/v1", ...env };
  const svc = new IntakeService(fullEnv, { chat: fakeChat(calls, failFor) });
  return { svc, calls, env: fullEnv };
}

const sha = async (bytes) => [...new Uint8Array(await crypto.subtle.digest("SHA-256", bytes))].map((x) => x.toString(16).padStart(2, "0")).join("");
const b64 = (bytes) => Buffer.from(bytes).toString("base64");

/** What the browser does: read the file, send the pages and the original, then submit. */
async function upload(svc, fname, { variant = "" } = {}) {
  const doc = CLEAN[fname];
  const original = new TextEncoder().encode(`ORIGINAL:${fname}${variant}`);
  const id = await svc.begin({ filename: fname, size: original.length, sha256: await sha(original), source_kind: doc.source_kind,
    page_count: doc.page_sizes.length, page_sizes: doc.page_sizes, chunk_count: 1, text_layer: doc.source_kind === "pdf_text" ? "text" : null });
  for (let n = 0; n < doc.page_sizes.length; n++) await svc.store.putPage(id, n, b64(new TextEncoder().encode(`PAGE:${fname}#${n}${variant}`)));
  await svc.store.putChunk(id, 0, b64(original));
  return (await svc.finish(id)).id;
}

async function drain(svc) {
  while (await svc.work());
}

const statusOf = async (svc) => Object.fromEntries((await svc.store.summaries()).map((d) => [d.filename, d.status]));

test("the 12 samples: 8 registered, 07 stopped as duplicate, 08/09/10 to a person", async () => {
  await svc12();
});

async function svc12() {
  const { svc, calls } = setup();
  await svc.store.ensureSchema();
  for (const f of FILES) await upload(svc, f);
  await drain(svc);
  const st = await statusOf(svc);
  assert.deepEqual(st, {
    "invoice_01.pdf": "auto_registered", "invoice_02.pdf": "auto_registered", "invoice_03.pdf": "auto_registered",
    "invoice_04.jpg": "auto_registered", "invoice_05.jpg": "auto_registered", "invoice_06.jpg": "auto_registered",
    "invoice_07.jpg": "duplicate", "invoice_08.jpg": "needs_review", "invoice_09.pdf": "needs_review", "invoice_10.jpg": "needs_review",
    "invoice_11.jpg": "auto_registered", "invoice_12.jpg": "auto_registered",
  });
  assert.equal((await svc.store.accountingRecords()).length, 8);
  assert.ok(calls.length >= 24 && calls.length <= 36);
  return svc;
}

test("same file twice costs one AI reading and is never registered twice", async () => {
  const { svc, calls } = setup();
  await svc.store.ensureSchema();
  await upload(svc, "invoice_04.jpg");
  await upload(svc, "invoice_04.jpg");
  await drain(svc);
  const docs = await svc.store.summaries();
  assert.deepEqual(docs.map((d) => d.status), ["auto_registered", "duplicate"]);
  assert.equal(docs[1].usd, 0);
  assert.equal(new Set(calls.map((c) => c[0])).size, 1);
  assert.equal(calls.filter((c) => c[0] === "invoice_04.jpg").length, 2); // one reading = the two AI readers
});

test("two copies read at the same time: only one gets in", async () => {
  const { svc } = setup({ WORK_SLOTS: "2" });
  await svc.store.ensureSchema();
  await upload(svc, "invoice_05.jpg", { variant: "-scanA" });
  await upload(svc, "invoice_05.jpg", { variant: "-scanB" }); // different bytes, same invoice
  await Promise.all([svc.work(), svc.work()]);
  const st = (await svc.store.summaries()).map((d) => d.status).sort();
  assert.deepEqual(st, ["auto_registered", "duplicate"]);
  assert.equal((await svc.store.accountingRecords()).length, 1);
});

test("handwriting: approve only after ticking it; cannot approve twice", async () => {
  const { svc } = setup();
  await svc.store.ensureSchema();
  const id = await upload(svc, "invoice_08.jpg");
  await drain(svc);
  const doc = await svc.store.get(id);
  const payload = { ...doc.payload, due_date: "2026-03-15" };
  const refused = await svc.approve(id, payload, "tanaka", []);
  assert.ok(refused.refused.length && refused.status === "needs_review");
  const codes = refused.refused.map((i) => i.code);
  const done = await svc.approve(id, payload, "tanaka", codes);
  assert.equal(done.status, "registered");
  assert.equal((await svc.store.accountingRecords())[0].due_date, "2026-03-15");
  await assert.rejects(svc.approve(id, payload, "tanaka", codes), /only documents waiting for review/);
  assert.ok(done.audit.some((a) => a.actor === "tanaka" && a.event.startsWith("approved")));
});

test("a ¥1 total error cannot be forced through: the accounting system refuses it", async () => {
  const { svc } = setup();
  await svc.store.ensureSchema();
  const id = await upload(svc, "invoice_09.pdf");
  await drain(svc);
  const doc = await svc.store.get(id);
  const result = await svc.approve(id, doc.payload, "tanaka", doc.issues.map((i) => i.code));
  assert.equal(result.api.error.code, "AMOUNT_MISMATCH");
  assert.equal(result.status, "needs_review");
});

test("an AI outage marks the invoice failed; Try again reads it", async () => {
  const failFor = new Set(["invoice_06.jpg"]);
  const { svc } = setup({}, failFor);
  await svc.store.ensureSchema();
  const id = await upload(svc, "invoice_06.jpg");
  await drain(svc);
  assert.equal((await svc.store.get(id)).status, "failed");
  failFor.clear();
  await svc.retry(id);
  await drain(svc);
  assert.equal((await svc.store.get(id)).status, "auto_registered");
});

test("a damaged upload is refused", async () => {
  const { svc } = setup();
  await svc.store.ensureSchema();
  const id = await svc.begin({ filename: "x.jpg", size: 3, sha256: "0".repeat(64), source_kind: "image", page_count: 1,
    page_sizes: [[1000, 1400]], chunk_count: 1 });
  await svc.store.putPage(id, 0, b64(new TextEncoder().encode("PAGE:x")));
  await svc.store.putChunk(id, 0, b64(new TextEncoder().encode("abc")));
  await assert.rejects(svc.finish(id), /damaged/);
  assert.equal((await svc.store.get(id)).status, "failed");
});

test("bad uploads get a plain message", async () => {
  const { svc } = setup();
  await svc.store.ensureSchema();
  const ok = { filename: "a.pdf", size: 10, sha256: "a".repeat(64), source_kind: "image", page_count: 1, page_sizes: [[100, 100]], chunk_count: 1 };
  await assert.rejects(svc.begin({ ...ok, filename: "a.exe" }), /not supported/);
  await assert.rejects(svc.begin({ ...ok, size: 0 }), /empty/);
  await assert.rejects(svc.begin({ ...ok, size: 16 * 1024 * 1024 }), /15 MB/);
  await assert.rejects(svc.begin({ ...ok, page_sizes: [] }), /page sizes/);
});

test("the web API: password needed for uploads, reading the queue works without it", async () => {
  const { env } = setup({ ACTION_TOKEN: "secret-pass" });
  env.ASSETS = { fetch: async () => new Response("<html>") };
  const ctx = { waitUntil() {} };
  const call = (method, path, bodyObj, token) => app.fetch(new Request(`https://x${path}`, {
    method, body: bodyObj ? JSON.stringify(bodyObj) : undefined,
    headers: { "Content-Type": "application/json", ...(token ? { "X-Action-Token": token } : {}) },
  }), env, ctx);
  const meta = { filename: "a.jpg", size: 10, sha256: "a".repeat(64), source_kind: "image", page_count: 1, page_sizes: [[100, 100]], chunk_count: 1 };
  assert.equal((await call("POST", "/api/documents", meta)).status, 401);
  assert.equal((await call("POST", "/api/documents", meta, "wrong")).status, 401);
  assert.equal((await call("POST", "/api/documents", meta, "secret-pass")).status, 200);
  assert.equal((await call("POST", "/api/reset", null)).status, 401);
  const work = await call("POST", "/api/work");
  assert.equal(work.status, 200);
  const cfg = await (await call("GET", "/api/config")).json();
  assert.equal(cfg.token_required, true);
  assert.equal(cfg.client_render, true);
  const page = await call("GET", "/");
  assert.equal(page.headers.get("X-Frame-Options"), "DENY");
  assert.equal((await call("GET", "/readyz")).status, 200);
  assert.equal((await call("GET", "/api/documents/nope")).status, 404);
});

test("readiness says what is missing", async () => {
  const env = { DB: new FakeD1(), ASSETS: { fetch: async () => new Response("") } };
  const r = await app.fetch(new Request("https://x/readyz"), env, { waitUntil() {} });
  assert.equal(r.status, 503);
  assert.match((await r.json()).config[0], /AI key is not set/);
});

// ---------------------------------------------------------------- public demo: daily AI limit
test("daily AI limit: uploads past the limit are refused with a clear message", async () => {
  const { svc, calls } = setup({ DAILY_AI_LIMIT: "2" });
  await svc.store.ensureSchema();
  await upload(svc, FILES[0]);
  await upload(svc, FILES[1]);
  await assert.rejects(upload(svc, FILES[2]), (e) => e.name === "Error" && /limit is reached/.test(e.message));
  await drain(svc);
  assert.equal(new Set(calls.map((c) => c[0])).size, 2); // only two invoices were sent to the AI
});

test("daily AI limit: two readings racing for the last place cannot both get it", async () => {
  const { svc } = setup({ DAILY_AI_LIMIT: "1" });
  await svc.store.ensureSchema();
  const got = await Promise.all([svc.store.takeAiRead("2026-12-14", 1), svc.store.takeAiRead("2026-12-14", 1)]);
  assert.deepEqual(got.sort(), [false, true]);
  assert.equal(await svc.store.aiReads("2026-12-14"), 1);
  assert.equal(await svc.store.takeAiRead("2026-12-15", 1), true); // a new day starts again
});

test("daily AI limit: a reading over the limit fails safely and reset does not clear the count", async () => {
  const { svc, calls } = setup({ DAILY_AI_LIMIT: "2" });
  await svc.store.ensureSchema();
  await upload(svc, FILES[0]);
  await upload(svc, FILES[1]);  // both admitted: 0 read + 1 waiting < 2
  const today = new Date(Date.now() + 9 * 3600 * 1000).toISOString().slice(0, 10);
  assert.equal(await svc.store.takeAiRead(today, 2), true); // another reader takes a place first (a race)
  await drain(svc);
  const docs = await svc.store.summaries();
  assert.deepEqual(docs.map((d) => d.status).sort(), ["auto_registered", "failed"]);
  assert.ok(docs.find((d) => d.status === "failed").open_issues.some((i) => i.code === "DAILY_LIMIT"));
  assert.equal(new Set(calls.map((c) => c[0])).size, 1); // the refused one never reached the AI
  await svc.store.reset();
  await assert.rejects(upload(svc, FILES[2]), /limit is reached/); // reset does not give the places back
});

test("daily AI limit: the same file again is still accepted (no AI needed) and does not use up the limit", async () => {
  const { svc, calls } = setup({ DAILY_AI_LIMIT: "1" });
  await svc.store.ensureSchema();
  await upload(svc, FILES[3]);
  await drain(svc);                          // the day's only place is used
  await upload(svc, FILES[3]);               // same bytes: let through
  await drain(svc);
  const today = new Date(Date.now() + 9 * 3600 * 1000).toISOString().slice(0, 10);
  assert.deepEqual((await svc.store.summaries()).map((d) => d.status).sort(), ["auto_registered", "duplicate"]);
  assert.equal(await svc.store.aiReads(today), 1);
  assert.equal(new Set(calls.map((c) => c[0])).size, 1);
  await assert.rejects(upload(svc, FILES[4]), /limit is reached/); // a new file is still refused
});

test("web API: without a reviewer password, actions are open and the limit answers 429", async () => {
  const env = { DB: new FakeD1(), LLM_API_KEY: "test", LLM_BASE_URL: "https://ai.example/v1", DAILY_AI_LIMIT: "1", ASSETS: { fetch: () => new Response("") } };
  const ctx = { waitUntil() {} };
  const cfg = await (await app.fetch(new Request("https://x/api/config"), env, ctx)).json();
  assert.equal(cfg.token_required, false);
  assert.equal(cfg.daily_ai_limit, 1);
  const svc = new IntakeService(env);
  await svc.store.ensureSchema();
  await svc.store.takeAiRead(new Date(Date.now() + 9 * 3600 * 1000).toISOString().slice(0, 10), 1);
  const resp = await app.fetch(new Request("https://x/api/documents", { method: "POST", body: JSON.stringify({}) }), env, ctx);
  assert.equal(resp.status, 400); // invalid upload is still checked first
  const doc = CLEAN[FILES[0]];
  const ok = await app.fetch(new Request("https://x/api/documents", { method: "POST", body: JSON.stringify({
    filename: FILES[0], size: 10, sha256: "a".repeat(64), source_kind: doc.source_kind, page_count: doc.page_sizes.length,
    page_sizes: doc.page_sizes, chunk_count: 1 }) }), env, ctx);
  assert.equal(ok.status, 429);
  assert.match((await ok.json()).detail, /limit is reached/);
});
