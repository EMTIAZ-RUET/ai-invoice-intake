// The ledger on Cloudflare D1 (SQLite): documents, their page images and original files, the history of each
// document, the copy of the accounting system's records, and a small lock table. Port of invoice_intake/adapters/store.py.

export const STATUSES = ["uploading", "queued", "processing", "auto_registered", "registered", "needs_review", "duplicate", "rejected", "failed"];
export const IN_PROGRESS = ["uploading", "queued", "processing"];

const SCHEMA = [
  `CREATE TABLE IF NOT EXISTS documents (
     id TEXT PRIMARY KEY, filename TEXT NOT NULL, sha256 TEXT NOT NULL, status TEXT NOT NULL,
     created_at TEXT NOT NULL, updated_at TEXT NOT NULL, claimed_at INTEGER,
     size INTEGER NOT NULL, source_kind TEXT NOT NULL, page_count INTEGER NOT NULL, chunk_count INTEGER NOT NULL,
     page_sizes_json TEXT NOT NULL, text_layer TEXT,
     summary_json TEXT, result_json TEXT, payload_json TEXT, issues_json TEXT, api_json TEXT,
     audit_json TEXT NOT NULL DEFAULT '[]')`,
  "CREATE INDEX IF NOT EXISTS idx_documents_sha ON documents(sha256)",
  "CREATE INDEX IF NOT EXISTS idx_documents_status ON documents(status)",
  "CREATE TABLE IF NOT EXISTS pages (doc_id TEXT NOT NULL, n INTEGER NOT NULL, b64 TEXT NOT NULL, PRIMARY KEY (doc_id, n))",
  "CREATE TABLE IF NOT EXISTS chunks (doc_id TEXT NOT NULL, n INTEGER NOT NULL, b64 TEXT NOT NULL, PRIMARY KEY (doc_id, n))",
  `CREATE TABLE IF NOT EXISTS acc_invoices (
     seq INTEGER PRIMARY KEY AUTOINCREMENT, accounting_id TEXT NOT NULL, partner_code TEXT NOT NULL,
     invoice_number TEXT NOT NULL, issue_date TEXT, due_date TEXT, subtotal INTEGER, tax_amount INTEGER,
     total_amount INTEGER, line_count INTEGER, UNIQUE (partner_code, invoice_number))`,
  "CREATE TABLE IF NOT EXISTS locks (name TEXT PRIMARY KEY, holder TEXT NOT NULL, until INTEGER NOT NULL)",
  // AI readings per day (Japan date), for the public demo's daily limit. Reset does not clear it.
  "CREATE TABLE IF NOT EXISTS ai_usage (day TEXT PRIMARY KEY, reads INTEGER NOT NULL)",
];

export const isoAt = (ms) => new Date(ms).toISOString().replace(/\.\d{3}Z$/, "+00:00");
export const now = () => isoAt(Date.now());
const parse = (s) => (s ? JSON.parse(s) : null);
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

export class Store {
  constructor(db) { this.db = db; }

  async ensureSchema() {
    if (this.ready) return;
    await this.db.batch(SCHEMA.map((sql) => this.db.prepare(sql)));
    this.ready = true;
  }

  // ------------------------------------------------------------------ documents
  async create({ id, filename, sha256, size, source_kind, page_count, chunk_count, page_sizes, text_layer }) {
    const at = now();
    await this.db.prepare(
      `INSERT INTO documents (id, filename, sha256, status, created_at, updated_at, size, source_kind, page_count,
         chunk_count, page_sizes_json, text_layer, audit_json) VALUES (?, ?, ?, 'uploading', ?, ?, ?, ?, ?, ?, ?, ?, ?)`)
      .bind(id, filename, sha256, at, at, size, source_kind, page_count, chunk_count, JSON.stringify(page_sizes),
        text_layer, JSON.stringify([{ at, actor: "system", event: "received" }])).run();
  }

  /** Append a history line and set any of: status, result, payload, issues, api. Keeps the list summary up to date. */
  async update(id, event, actor = "system", fields = {}) {
    const doc = await this.get(id);
    if (!doc) throw new Error(`no document ${id}`);
    const at = now();
    const cols = { updated_at: at, audit_json: JSON.stringify([...doc.audit, { at, actor, event }]) };
    for (const [key, value] of Object.entries(fields)) {
      if (key === "status") {
        if (!STATUSES.includes(value)) throw new Error(`unknown status ${value}`);
        cols.status = value;
        doc.status = value;
        if (value !== "processing") cols.claimed_at = null;
      } else {
        cols[`${key}_json`] = JSON.stringify(value);
        doc[key] = value;
      }
    }
    cols.summary_json = JSON.stringify(summary({ ...doc, updated_at: at }));
    const keys = Object.keys(cols);
    await this.db.prepare(`UPDATE documents SET ${keys.map((k) => `${k} = ?`).join(", ")} WHERE id = ?`)
      .bind(...keys.map((k) => cols[k]), id).run();
  }

  async get(id) {
    const row = await this.db.prepare("SELECT * FROM documents WHERE id = ?").bind(id).first();
    return row ? toDoc(row) : null;
  }

  /** The inbox list: summaries only (small), oldest first. */
  async summaries() {
    const { results } = await this.db.prepare(
      "SELECT id, filename, status, created_at, updated_at, summary_json FROM documents ORDER BY created_at, filename").all();
    return results.map((r) => (r.summary_json ? { ...JSON.parse(r.summary_json), status: r.status } : summary({ ...r, status: r.status })));
  }

  /** Count one AI reading for `day` if fewer than `limit` were made; false when the limit is reached.
   * One statement, so two readings starting at the same moment cannot both take the last place. */
  async takeAiRead(day, limit) {
    if (!(limit > 0)) return true;
    const row = await this.db.prepare(
      `INSERT INTO ai_usage (day, reads) VALUES (?, 1)
         ON CONFLICT(day) DO UPDATE SET reads = reads + 1 WHERE reads < ?
       RETURNING reads`).bind(day, limit).first();
    return Boolean(row);
  }

  async aiReads(day) {
    const row = await this.db.prepare("SELECT reads FROM ai_usage WHERE day = ?").bind(day).first();
    return row ? row.reads : 0;
  }

  async counts() {
    const { results } = await this.db.prepare("SELECT status, COUNT(*) AS n FROM documents GROUP BY status").all();
    return Object.fromEntries(results.map((r) => [r.status, r.n]));
  }

  /** Do we already hold this exact file (so it will not need the AI again)? */
  async hasFile(sha256) {
    return Boolean(await this.db.prepare(
      "SELECT 1 FROM documents WHERE sha256 = ? AND status NOT IN ('failed', 'rejected', 'uploading') LIMIT 1").bind(sha256).first());
  }

  async earlierSameFile(id, sha256) {
    const row = await this.db.prepare(
      `SELECT * FROM documents WHERE sha256 = ? AND id != ? AND status NOT IN ('failed', 'rejected', 'uploading')
         AND rowid < (SELECT rowid FROM documents WHERE id = ?) ORDER BY rowid LIMIT 1`).bind(sha256, id, id).first();
    return row ? toDoc(row) : null;
  }

  /** Invoices registered or waiting for review: a new copy of any of these is a duplicate. */
  async activePayloads(excludeId) {
    const { results } = await this.db.prepare(
      `SELECT id, payload_json, api_json FROM documents WHERE id != ? AND payload_json IS NOT NULL
         AND status NOT IN ('duplicate', 'rejected', 'failed', 'uploading', 'queued', 'processing') ORDER BY created_at, filename`)
      .bind(excludeId ?? "").all();
    return results.map((r) => {
      const api = parse(r.api_json)?.data || {};
      return { ...JSON.parse(r.payload_json), accounting_id: api.accounting_id ?? `pending review ${r.id}` };
    });
  }

  // ------------------------------------------------------------------ files
  async putPage(id, n, b64) {
    await this.db.prepare("INSERT OR REPLACE INTO pages (doc_id, n, b64) VALUES (?, ?, ?)").bind(id, n, b64).run();
  }
  async putChunk(id, n, b64) {
    await this.db.prepare("INSERT OR REPLACE INTO chunks (doc_id, n, b64) VALUES (?, ?, ?)").bind(id, n, b64).run();
  }
  async pages(id) {
    const { results } = await this.db.prepare("SELECT b64 FROM pages WHERE doc_id = ? ORDER BY n").bind(id).all();
    return results.map((r) => r.b64);
  }
  async page(id, n) {
    return (await this.db.prepare("SELECT b64 FROM pages WHERE doc_id = ? AND n = ?").bind(id, n).first())?.b64 ?? null;
  }
  async chunks(id) {
    const { results } = await this.db.prepare("SELECT b64 FROM chunks WHERE doc_id = ? ORDER BY n").bind(id).all();
    return results.map((r) => r.b64);
  }
  async uploadedParts(id) {
    const p = await this.db.prepare("SELECT COUNT(*) AS n FROM pages WHERE doc_id = ?").bind(id).first();
    const c = await this.db.prepare("SELECT COUNT(*) AS n FROM chunks WHERE doc_id = ?").bind(id).first();
    return { pages: p.n, chunks: c.n };
  }

  // ------------------------------------------------------------------ queue
  /** Take the oldest queued document, but only if fewer than `slots` are being read right now (keeps AI load low). */
  async claim(slots, staleMs = 5 * 60 * 1000) {
    const t = Date.now();
    await this.db.prepare("UPDATE documents SET status = 'queued', claimed_at = NULL WHERE status = 'processing' AND claimed_at < ?")
      .bind(t - staleMs).run(); // a reader that died (tab closed, crash): put it back in the queue
    await this.db.prepare("UPDATE documents SET status = 'failed' WHERE status = 'uploading' AND created_at < ?")
      .bind(isoAt(t - 30 * 60 * 1000)).run(); // an upload that never finished
    const { results } = await this.db.prepare(
      `UPDATE documents SET status = 'processing', claimed_at = ?
         WHERE id = (SELECT id FROM documents WHERE status = 'queued' ORDER BY rowid LIMIT 1)
           AND (SELECT COUNT(*) FROM documents WHERE status = 'processing') < ? RETURNING id`).bind(t, slots).all();
    return results[0]?.id ?? null;
  }

  // ------------------------------------------------------------------ lock (one decision at a time)
  async withLock(name, fn, ttlMs = 30000) {
    const holder = crypto.randomUUID();
    for (let i = 0; ; i++) {
      const t = Date.now();
      await this.db.prepare(
        `INSERT INTO locks (name, holder, until) VALUES (?, ?, ?)
           ON CONFLICT(name) DO UPDATE SET holder = excluded.holder, until = excluded.until WHERE locks.until < ?`)
        .bind(name, holder, t + ttlMs, t).run();
      const row = await this.db.prepare("SELECT holder FROM locks WHERE name = ?").bind(name).first();
      if (row?.holder === holder) break;
      if (i > 120) throw new Error("busy: another invoice is being decided, try again");
      await sleep(250);
    }
    try {
      return await fn();
    } finally {
      await this.db.prepare("DELETE FROM locks WHERE name = ? AND holder = ?").bind(name, holder).run();
    }
  }

  // ------------------------------------------------------------------ accounting system copy
  async accountingRecords() {
    const { results } = await this.db.prepare(
      `SELECT accounting_id, partner_code, invoice_number, issue_date, due_date, subtotal, tax_amount, total_amount, line_count
         FROM acc_invoices ORDER BY seq`).all();
    return results;
  }
  async addAccountingRecord(r) {
    await this.db.prepare(
      `INSERT INTO acc_invoices (accounting_id, partner_code, invoice_number, issue_date, due_date, subtotal, tax_amount,
         total_amount, line_count) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)`)
      .bind(r.accounting_id, r.partner_code, r.invoice_number, r.issue_date, r.due_date, r.subtotal, r.tax_amount,
        r.total_amount, r.line_count).run();
  }

  async reset() {
    const n = (await this.db.prepare("SELECT COUNT(*) AS n FROM acc_invoices").first()).n;
    await this.db.batch(["documents", "pages", "chunks", "acc_invoices", "locks"].map((t) => this.db.prepare(`DELETE FROM ${t}`)));
    return n;
  }
}

function toDoc(row) {
  const doc = { ...row, page_sizes: parse(row.page_sizes_json) };
  for (const key of ["result", "payload", "issues", "api", "audit"]) doc[key] = parse(row[`${key}_json`]);
  for (const key of Object.keys(row)) if (key.endsWith("_json")) delete doc[key];
  delete doc.text_layer;
  doc.audit = doc.audit || [];
  return doc;
}

/** The short form shown in the inbox (same fields as the Python app's _summary). */
export function summary(doc) {
  const payload = doc.payload || {};
  const result = doc.result || {};
  return {
    id: doc.id, filename: doc.filename, status: doc.status,
    decision: result.decision ?? null, partner_code: payload.partner_code ?? null,
    supplier_name: result.record?.supplier_name ?? null,
    invoice_number: payload.invoice_number ?? null, total_amount: payload.total_amount ?? null,
    issue_date: payload.issue_date ?? null, due_date: payload.due_date ?? null,
    open_issues: (doc.issues || []).filter((i) => i.severity !== "info"),
    accounting_id: doc.api?.data?.accounting_id ?? null,
    usd: result.usage?.usd_known ?? null, processing_s: result.processing_s ?? null,
    created_at: doc.created_at, updated_at: doc.updated_at,
  };
}
