// The whole invoice-intake system on Cloudflare Pages (free plan): the screen, the API, the AI reading and the
// accounting system copy. Same API as invoice_intake/web/app.py, plus three upload steps because the browser turns
// PDFs/photos into page images (Cloudflare's free plan cannot run a PDF renderer).
import { IntakeService, LimitError, UploadError, b64ToBytes, problems, settings, todayJapan } from "./service.js";
import { summary } from "./store.js";

const VERSION = "0.3.0-cloudflare";
const SAMPLES = ["invoice_01.pdf", "invoice_02.pdf", "invoice_03.pdf", "invoice_04.jpg", "invoice_05.jpg", "invoice_06.jpg",
  "invoice_07.jpg", "invoice_08.jpg", "invoice_09.pdf", "invoice_10.jpg", "invoice_11.jpg", "invoice_12.jpg"];
const MAX_PART_CHARS = 1_900_000; // one page image or one file part (D1 keeps up to 2 MB per row)

const SECURITY_HEADERS = {
  "X-Content-Type-Options": "nosniff",
  "Referrer-Policy": "no-referrer",
  "X-Frame-Options": "DENY",
  "Content-Security-Policy":
    "default-src 'self'; img-src 'self' data: blob:; style-src 'self' 'unsafe-inline'; script-src 'self' 'unsafe-inline'; worker-src 'self' blob:",
};

class HttpError extends Error {
  constructor(status, detail) { super(detail); this.status = status; }
}

function headers(resp, extra = {}) {
  const out = new Response(resp.body, resp);
  for (const [k, v] of Object.entries({ ...SECURITY_HEADERS, ...extra })) out.headers.set(k, v);
  return out;
}
const json = (body, status = 200, extra = {}) =>
  headers(new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json; charset=utf-8", "Cache-Control": "no-store" } }), extra);

function guard(request, env) {
  const token = env.ACTION_TOKEN || "";
  if (!token) return;
  const given = request.headers.get("X-Action-Token") || "";
  // constant-time compare
  let diff = given.length ^ token.length;
  for (let i = 0; i < Math.max(given.length, token.length); i++) diff |= (given.charCodeAt(i) || 0) ^ (token.charCodeAt(i) || 0);
  if (diff) throw new HttpError(401, "This action needs the reviewer password.");
}

async function body(request) {
  try { return await request.json(); } catch { throw new HttpError(400, "The request body must be JSON."); }
}

export default {
  async fetch(request, env, ctx) {
    const url = new URL(request.url);
    const path = url.pathname;
    const started = Date.now();
    const rid = request.headers.get("X-Request-ID") || crypto.randomUUID().slice(0, 12);
    let resp;
    try {
      resp = await route(request, env, ctx, url, path);
    } catch (e) {
      if (e instanceof HttpError) resp = json({ detail: e.message }, e.status);
      else if (e instanceof LimitError) resp = json({ detail: e.message }, 429);
      else if (e instanceof UploadError) resp = json({ detail: e.message }, 400);
      else {
        console.error(JSON.stringify({ level: "error", msg: "unhandled error", path, request_id: rid, error: String(e?.stack || e) }));
        resp = json({ detail: "Something went wrong on the server.", request_id: rid }, 500);
      }
    }
    const ms = Date.now() - started;
    if (request.method !== "GET" || resp.status >= 400 || ms > 3000) {
      console.log(JSON.stringify({ level: "info", msg: "request", method: request.method, path, status: resp.status, ms, request_id: rid }));
    }
    resp.headers.set("X-Request-ID", rid);
    return resp;
  },
};

async function route(request, env, ctx, url, path) {
  const method = request.method;
  if (!path.startsWith("/api/") && !["/healthz", "/readyz"].includes(path)) {
    if (method !== "GET" && method !== "HEAD") throw new HttpError(405, "Method not allowed.");
    return headers(await env.ASSETS.fetch(request));
  }
  const svc = new IntakeService(env);
  if (env.DB) await svc.store.ensureSchema();
  const s = settings(env);
  const m = (re) => path.match(re);
  let p;

  if (path === "/healthz") return json({ ok: true, version: VERSION });
  if (path === "/readyz") {
    const config = problems(env);
    let accounting = "unreachable";
    let counts = {};
    if (env.DB) {
      counts = await svc.store.counts();
      accounting = { status: "ok", registered_invoices: (await svc.store.accountingRecords()).length };
    }
    const ready = !config.length && typeof accounting === "object";
    return json({ ready, config, accounting_api: accounting, workers: workerStatus(counts, s) }, ready ? 200 : 503);
  }

  if (method === "GET") {
    if (path === "/api/config") {
      return json({ version: VERSION, models: s.models, policy: s.policy, auto_register: s.autoRegister, min_scan_dpi: s.minScanDpi,
        token_required: s.tokenRequired, problems: problems(env), readonly: false, client_render: true, samples: SAMPLES, work_slots: s.slots,
        daily_ai_limit: s.dailyAiLimit, ai_reads_today: s.dailyAiLimit && env.DB ? await svc.store.aiReads(todayJapan()) : null });
    }
    if (path === "/api/documents") return json(await svc.store.summaries());
    if (path === "/api/stats") return json(await stats(svc, s));
    if (path === "/api/export.csv") return exportCsv(svc);
    if ((p = m(/^\/api\/documents\/(\w+)$/))) {
      const doc = await must(svc, p[1]);
      return json({ ...doc, summary: summary(doc), partners: svc.partners });
    }
    if ((p = m(/^\/api\/documents\/(\w+)\/pages\/(\d+)\.jpg$/))) {
      const b64 = await svc.store.page(p[1], Number(p[2]));
      if (!b64) throw new HttpError(404, "No such page.");
      return headers(new Response(b64ToBytes(b64), { headers: { "Content-Type": "image/jpeg", "Cache-Control": "private, max-age=86400" } }));
    }
    if ((p = m(/^\/api\/documents\/(\w+)\/file$/))) {
      const doc = await must(svc, p[1]);
      const parts = (await svc.store.chunks(p[1])).map(b64ToBytes);
      if (!parts.length) throw new HttpError(404, "File missing.");
      const type = doc.filename.toLowerCase().endsWith(".pdf") ? "application/pdf" : "application/octet-stream";
      return headers(new Response(new Blob(parts), { headers: { "Content-Type": type,
        "Content-Disposition": `inline; filename*=UTF-8''${encodeURIComponent(doc.filename)}` } }));
    }
    throw new HttpError(404, "Not found.");
  }

  // ---------------------------------------------------------------- actions
  if (method === "POST" && path === "/api/work") {
    // Any open screen keeps the queue moving. Spends AI credit only on files a password holder uploaded.
    const job = svc.work();
    ctx.waitUntil(job.catch(() => {})); // finish even if the browser tab closes
    const doc = await job;
    return json(doc ? { processed: summary(doc) } : { idle: true, ...workerStatus(await svc.store.counts(), s) });
  }
  if (method === "POST" && path === "/api/documents") {
    guard(request, env);
    return json({ id: await svc.begin(await body(request)) });
  }
  if (method === "PUT" && (p = m(/^\/api\/documents\/(\w+)\/(pages|chunks)\/(\d+)$/))) {
    guard(request, env);
    const doc = await must(svc, p[1]);
    if (doc.status !== "uploading") throw new HttpError(409, "This upload is already finished.");
    const n = Number(p[3]);
    const limit = p[2] === "pages" ? doc.page_count : doc.chunk_count;
    if (n >= limit) throw new HttpError(400, "No such part.");
    const text = await request.text();
    if (text.length > MAX_PART_CHARS || !/^[A-Za-z0-9+/]*={0,2}$/.test(text.slice(-8)) || !text.length) throw new HttpError(400, "Part too large or not base64.");
    if (p[2] === "pages") await svc.store.putPage(p[1], n, text);
    else await svc.store.putChunk(p[1], n, text);
    return json({ ok: true });
  }
  if (method === "POST" && (p = m(/^\/api\/documents\/(\w+)\/submit$/))) {
    guard(request, env);
    return json(summary(await svc.finish(p[1])));
  }
  if (method === "POST" && (p = m(/^\/api\/documents\/(\w+)\/validate$/))) {
    await must(svc, p[1]);
    const b = await body(request);
    return json(await svc.revalidate(p[1], b.payload || {}));
  }
  if (method === "POST" && (p = m(/^\/api\/documents\/(\w+)\/approve$/))) {
    guard(request, env);
    await must(svc, p[1]);
    const b = await body(request);
    const reviewer = String(b.reviewer || "").trim();
    if (!reviewer) throw new HttpError(400, "Please type your name (it is saved in the history).");
    return json(await svc.approve(p[1], b.payload || {}, reviewer, Array.isArray(b.acknowledged) ? b.acknowledged.map(String) : []));
  }
  if (method === "POST" && (p = m(/^\/api\/documents\/(\w+)\/reject$/))) {
    guard(request, env);
    await must(svc, p[1]);
    const b = await body(request);
    return json(await svc.reject(p[1], String(b.reviewer || "").trim() || "unknown", String(b.reason || "")));
  }
  if (method === "POST" && (p = m(/^\/api\/documents\/(\w+)\/retry$/))) {
    guard(request, env);
    await must(svc, p[1]);
    return json(summary(await svc.retry(p[1])));
  }
  if (method === "POST" && path === "/api/reset") {
    guard(request, env);
    const c = await svc.store.counts();
    if ((c.queued || 0) + (c.processing || 0) + (c.uploading || 0)) throw new HttpError(409, "Please wait until all invoices are read, then reset.");
    return json({ ledger: "cleared", accounting_api: { removed: await svc.store.reset() } });
  }
  throw new HttpError(404, "Not found.");
}

async function must(svc, id) {
  const doc = await svc.store.get(id);
  if (!doc) throw new HttpError(404, "No such document.");
  return doc;
}

function workerStatus(counts, s) {
  return { workers: s.slots, queued: (counts.queued || 0) + (counts.uploading || 0), busy: counts.processing || 0, mode: "browser-driven" };
}

async function stats(svc, s) {
  const docs = await svc.store.summaries();
  const byStatus = {};
  for (const d of docs) byStatus[d.status] = (byStatus[d.status] || 0) + 1;
  const times = docs.map((d) => d.processing_s).filter((x) => x);
  const usd = docs.reduce((n, d) => n + (d.usd || 0), 0);
  return {
    total: docs.length, by_status: byStatus, usd_known: Math.round(usd * 1e6) / 1e6,
    avg_processing_s: times.length ? Math.round((times.reduce((a, b) => a + b, 0) / times.length) * 10) / 10 : null,
    registered_amount: docs.filter((d) => ["auto_registered", "registered"].includes(d.status)).reduce((n, d) => n + (d.total_amount || 0), 0),
    workers: workerStatus(await svc.store.counts(), s),
  };
}

async function exportCsv(svc) {
  const cell = (v) => {
    const t = v === null || v === undefined ? "" : String(v);
    return /[",\r\n]/.test(t) ? `"${t.replaceAll('"', '""')}"` : t;
  };
  const rows = [["filename", "status", "partner_code", "invoice_number", "issue_date", "due_date", "total_amount", "accounting_id", "open_issues"]];
  for (const d of await svc.store.summaries()) {
    rows.push([d.filename, d.status, d.partner_code, d.invoice_number, d.issue_date, d.due_date, d.total_amount, d.accounting_id,
      d.open_issues.map((i) => i.code).join("; ")]);
  }
  const text = "﻿" + rows.map((r) => r.map(cell).join(",")).join("\r\n") + "\r\n";
  return headers(new Response(text, { headers: { "Content-Type": "text/csv; charset=utf-8", "Content-Disposition": "attachment; filename=invoices.csv" } }));
}
