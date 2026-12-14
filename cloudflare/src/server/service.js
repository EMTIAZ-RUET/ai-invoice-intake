// Reading, deciding, registering, and the human actions. Port of invoice_intake/service.py.
import { createInvoice } from "../core/accounting.js";
import { PARTNERS } from "../core/master.js";
import { DEFAULT_MODELS, duplicateIssues, process as decideDocument, runExtractions, summarizeUsage } from "../core/pipeline.js";
import { buildPayload, checkRecord, decide, issue } from "../core/validate.js";
import { makeChat } from "./llm.js";
import { Store } from "./store.js";

export const SUPPORTED = [".pdf", ".jpg", ".jpeg", ".png", ".tif", ".tiff", ".webp"];
export const MAX_UPLOAD_BYTES = 15 * 1024 * 1024;
export const MAX_PAGES = 30;

export class UploadError extends Error {}

/** The public demo's daily AI limit is reached (HTTP 429). */
export class LimitError extends UploadError {}

export function settings(env) {
  const models = (env.EXTRACTION_MODELS || DEFAULT_MODELS.join(",")).split(",").map((m) => m.trim()).filter(Boolean);
  return {
    models,
    policy: env.CONSENSUS_POLICY || "majority",
    autoRegister: (env.AUTO_REGISTER || "true").toLowerCase() === "true",
    minScanDpi: Number(env.MIN_SCAN_DPI || 90),
    slots: Math.max(1, Number(env.WORK_SLOTS || 1)),
    tokenRequired: Boolean(env.ACTION_TOKEN),
    // Public demo without a password: at most this many AI readings per day (Japan time). 0 = no limit.
    dailyAiLimit: Math.max(0, Math.floor(Number(env.DAILY_AI_LIMIT || 0)) || 0),
  };
}

/** Same checks as invoice_intake/settings.py: what stops the system from doing its job. */
export function problems(env) {
  const out = [];
  const s = settings(env);
  if (!env.LLM_API_KEY) out.push("The AI key is not set (secret LLM_API_KEY). The AI cannot read invoices without it.");
  if (!env.LLM_BASE_URL) out.push("The AI provider address is not set (secret LLM_BASE_URL). Any OpenAI-compatible API works.");
  if (s.models.length < 2) out.push("EXTRACTION_MODELS needs at least 2 models (two readers that check each other).");
  if (!["majority", "strict"].includes(s.policy)) out.push("CONSENSUS_POLICY must be majority or strict.");
  if (!Number.isFinite(s.minScanDpi)) out.push("MIN_SCAN_DPI must be a number.");
  if (!env.DB) out.push("The database (D1 binding DB) is missing.");
  return out;
}

/** Today in Japan (the invoices are Japanese): 'YYYY-MM-DD'. */
export const todayJapan = () => new Date(Date.now() + 9 * 3600 * 1000).toISOString().slice(0, 10);

export class IntakeService {
  constructor(env, { chat } = {}) {
    this.env = env;
    this.store = new Store(env.DB);
    this.s = settings(env);
    this.chat = chat || makeChat(env);
    this.partners = PARTNERS;
  }

  async knownInvoices(excludeId) {
    return [...(await this.store.accountingRecords()), ...(await this.store.activePayloads(excludeId))];
  }

  // ------------------------------------------------------------------ intake
  /** Step 1 of an upload: the browser sends what it read from the file (pages follow in separate requests). */
  async begin(meta) {
    const name = String(meta.filename || "").slice(0, 200);
    const suffix = (name.match(/\.[^.]+$/)?.[0] || "").toLowerCase();
    if (!SUPPORTED.includes(suffix)) throw new UploadError(`${name}: this file type is not supported (use PDF, JPG, PNG, TIFF or WEBP)`);
    if (!(meta.size > 0)) throw new UploadError(`${name}: the file is empty`);
    if (meta.size > MAX_UPLOAD_BYTES) throw new UploadError(`${name}: the file is larger than 15 MB`);
    const pages = Number(meta.page_count);
    if (!(pages >= 1 && pages <= MAX_PAGES)) throw new UploadError(`${name}: 1 to ${MAX_PAGES} pages, please`);
    if (!Array.isArray(meta.page_sizes) || meta.page_sizes.length !== pages ||
        !meta.page_sizes.every((p) => Array.isArray(p) && p.length === 2 && p.every((x) => Number.isInteger(x) && x > 0 && x <= 4000))) {
      throw new UploadError(`${name}: page sizes are missing`);
    }
    if (!/^[0-9a-f]{64}$/.test(meta.sha256 || "")) throw new UploadError(`${name}: file fingerprint is missing`);
    if (!["pdf_text", "pdf_scan", "image"].includes(meta.source_kind)) throw new UploadError(`${name}: unknown file kind`);
    const chunks = Number(meta.chunk_count);
    if (!(chunks >= 1 && chunks <= 40)) throw new UploadError(`${name}: wrong number of file parts`);
    await this.checkDailyLimit(meta.sha256);
    const id = crypto.randomUUID().replaceAll("-", "").slice(0, 12);
    await this.store.create({
      id, filename: name, sha256: meta.sha256, size: meta.size, source_kind: meta.source_kind, page_count: pages,
      chunk_count: chunks, page_sizes: meta.page_sizes,
      text_layer: meta.source_kind === "pdf_text" ? String(meta.text_layer || "").slice(0, 200000) : null,
    });
    return id;
  }

  /** Refuse a new upload when today's AI readings plus the ones already waiting would pass the limit.
   * A file we already have is let through: it is recognised as a duplicate without any AI call. */
  async checkDailyLimit(sha256 = null) {
    const limit = this.s.dailyAiLimit;
    if (!limit) return;
    if (sha256 && await this.store.hasFile(sha256)) return;
    const counts = await this.store.counts();
    const waiting = (counts.uploading || 0) + (counts.queued || 0) + (counts.processing || 0);
    if ((await this.store.aiReads(todayJapan())) + waiting >= limit) {
      throw new LimitError(`The public demo reads up to ${limit} invoices with AI per day, and today's limit is reached. ` +
        "Please try again tomorrow (Japan time), or run it on your own computer with Docker.");
    }
  }

  /** Step 3: everything arrived. Check the file fingerprint, then put it in the queue. */
  async finish(id) {
    const doc = await this.store.get(id);
    if (!doc) throw new UploadError("No such document.");
    if (doc.status !== "uploading") return doc;
    const parts = await this.store.uploadedParts(id);
    if (parts.pages !== doc.page_count || parts.chunks !== doc.chunk_count) throw new UploadError(`${doc.filename}: the upload is not complete`);
    const bytes = (await this.store.chunks(id)).map(b64ToBytes);
    const total = bytes.reduce((n, b) => n + b.length, 0);
    const all = new Uint8Array(total);
    let off = 0;
    for (const b of bytes) { all.set(b, off); off += b.length; }
    const sha = [...new Uint8Array(await crypto.subtle.digest("SHA-256", all))].map((x) => x.toString(16).padStart(2, "0")).join("");
    if (sha !== doc.sha256 || total !== doc.size) {
      await this.store.update(id, "upload damaged (fingerprint does not match)", "system", { status: "failed",
        issues: [issue("UPLOAD_DAMAGED", "block", "the file arrived damaged - please upload it again")] });
      throw new UploadError(`${doc.filename}: the file arrived damaged, please upload it again`);
    }
    await this.store.update(id, "queued", "system", { status: "queued" });
    return this.store.get(id);
  }

  /** Read the next queued document, if any and if a reading slot is free. */
  async work() {
    const id = await this.store.claim(this.s.slots);
    return id ? this.process(id) : null;
  }

  async process(id) {
    const started = Date.now();
    const row = await this.store.get(id);
    try {
      const earlier = await this.store.earlierSameFile(id, row.sha256);
      if (earlier) { // same bytes as an earlier upload: no AI call (saves cost), never registered twice
        const dup = issue("DUPLICATE_FILE", "block", `identical file already received as ${earlier.filename} (status ${earlier.status})`);
        await this.store.update(id, "same file received before - not sent to AI", "system", {
          status: "duplicate", payload: earlier.payload, issues: [dup],
          result: { ...(earlier.result || {}), decision: "duplicate", usage: summarizeUsage([]), processing_s: null },
        });
        return this.store.get(id);
      }
      if (!(await this.store.takeAiRead(todayJapan(), this.s.dailyAiLimit))) { // hard stop, even under races
        await this.store.update(id, "daily AI limit reached - not sent to AI", "system", { status: "failed",
          issues: [issue("DAILY_LIMIT", "block", `the public demo's limit of ${this.s.dailyAiLimit} AI readings per day is reached - ` +
            "click Try again tomorrow (Japan time)")] });
        return this.store.get(id);
      }
      await this.store.update(id, "AI reading started", "system", { status: "processing" });
      const full = await this.env.DB.prepare("SELECT text_layer FROM documents WHERE id = ?").bind(id).first();
      const doc = {
        filename: row.filename, sha256: row.sha256, source_kind: row.source_kind, page_sizes: row.page_sizes,
        text_layer: full?.text_layer || null, pages_b64: await this.store.pages(id),
      };
      const extractions = await runExtractions(doc, this.s.models, this.chat); // slow part, outside the lock
      return await this.store.withLock("decide", async () => {
        const result = decideDocument(doc, {
          partners: this.partners, extractions, registered: await this.knownInvoices(id), today: todayJapan(),
          policy: this.s.policy, minScanDpi: this.s.minScanDpi,
        });
        result.processing_s = Math.round((Date.now() - started) / 100) / 10;
        if (result.record === null) {
          await this.store.update(id, "AI could not read the file", "system", { status: "failed", result, issues: result.issues });
          return this.store.get(id);
        }
        const status = result.decision === "duplicate" ? "duplicate" : "needs_review";
        await this.store.update(id, `AI reading done: ${result.decision}`, "system",
          { status, result, payload: result.payload, issues: result.issues });
        if (result.decision === "auto_register" && this.s.autoRegister) return this.register(id, result.payload, "auto");
        return this.store.get(id);
      });
    } catch (e) { // one bad file must never stop the queue
      console.error(JSON.stringify({ level: "error", msg: "processing failed", doc_id: id, error: String(e?.stack || e) }));
      await this.store.update(id, `processing error: ${e?.name || "Error"}`, "system", {
        status: "failed", issues: [issue("INTERNAL_ERROR", "block", `${e?.name || "Error"}: ${e?.message || e}`.slice(0, 300))],
      });
      return this.store.get(id);
    }
  }

  async retry(id) {
    const doc = await this.store.get(id);
    if (doc.status !== "failed") throw new UploadError("only failed documents can be retried");
    const parts = await this.store.uploadedParts(id);
    if (parts.pages !== doc.page_count) throw new UploadError("the upload never finished - please upload the file again");
    await this.checkDailyLimit(); // a retry always needs the AI
    await this.store.update(id, "retry requested", "system", { status: "queued" });
    return this.store.get(id);
  }

  // ------------------------------------------------------------------ human actions
  /** Run the checks on a human-edited payload (no AI call). */
  async revalidate(id, payload) {
    const doc = await this.store.get(id);
    const record = payloadToRecord(payload, doc.result);
    let [issues, partner] = checkRecord(record, this.partners, todayJapan());
    if (payload.partner_code && partner.partner_code !== payload.partner_code) {
      issues = issues.filter((i) => !i.code.startsWith("PARTNER"));
      if (!this.partners.some((p) => p.partner_code === payload.partner_code)) {
        issues.push(issue("PARTNER_NOT_MATCHED", "block", `${payload.partner_code} is not in the master`));
      } else {
        issues.push(issue("PARTNER_OVERRIDDEN", "review",
          `reviewer chose ${payload.partner_code}; the printed supplier matched ${partner.partner_code || "no master entry"}`, "partner_code"));
      }
    }
    return issues.concat(duplicateIssues(record, payload.partner_code ?? null, doc.sha256, await this.knownInvoices(id), new Set()));
  }

  /** 'review' items must be ticked; 'block' items cannot be approved. */
  async approve(id, payload, reviewer, acknowledged) {
    if ((await this.store.get(id)).status !== "needs_review") throw new UploadError("only documents waiting for review can be approved");
    return this.store.withLock("decide", async () => {
      const issues = await this.revalidate(id, payload);
      const blocking = issues.filter((i) => i.severity === "block");
      const unticked = issues.filter((i) => i.severity === "review" && !acknowledged.includes(i.code));
      if (blocking.length || unticked.length) {
        await this.store.update(id, "approval refused by checks", reviewer, { payload, issues });
        return { ...(await this.store.get(id)), refused: [...blocking, ...unticked] };
      }
      await this.store.update(id, `approved (checked: ${acknowledged.join(", ") || "nothing to check"})`, reviewer, { payload, issues });
      return this.register(id, payload, reviewer);
    });
  }

  async reject(id, reviewer, reason) {
    await this.store.update(id, `rejected: ${reason}`, reviewer, { status: "rejected" });
    return this.store.get(id);
  }

  /** Send to the accounting system (the copy kept in D1). Called inside the decide lock. */
  async register(id, payload, actor) {
    let body;
    try {
      const ledger = { records: await this.store.accountingRecords() };
      [, body] = createInvoice(ledger, structuredClone(payload), this.partners);
      if (body.success) await this.store.addAccountingRecord(body.data);
    } catch (e) {
      await this.store.update(id, `accounting system unreachable: ${e.message}`, actor, {
        status: "needs_review", api: { success: false, error: { code: "API_UNREACHABLE", message: String(e.message) } },
      });
      return this.store.get(id);
    }
    if (body.success) {
      await this.store.update(id, `registered as ${body.data.accounting_id}`, actor,
        { status: actor === "auto" ? "auto_registered" : "registered", api: body });
    } else {
      const code = body.error.code;
      await this.store.update(id, `accounting system refused: ${code}`, actor,
        { status: code === "DUPLICATE_INVOICE" ? "duplicate" : "needs_review", api: body });
    }
    return this.store.get(id);
  }
}

/** Reverse of buildPayload, keeping what only the paper says (boxed total, footer number, handwriting). */
export function payloadToRecord(payload, result) {
  const original = result?.record || {};
  return {
    ...original,
    supplier_name: original.supplier_name ?? null, invoice_number: payload.invoice_number ?? null,
    issue_date: payload.issue_date ?? null, due_date: payload.due_date ?? null,
    lines: payload.lines || [], subtotal: payload.subtotal ?? null,
    tax_amount: payload.tax_amount ?? null, total_amount: payload.total_amount ?? null,
    header_total: original.header_total ?? null,
    invoice_number_footer: original.invoice_number_footer ?? null,
    annotations: original.annotations || [],
    tax_breakdown: [],
    normalization_problems: [],
  };
}

export function b64ToBytes(b64) {
  if (typeof Uint8Array.fromBase64 === "function") return Uint8Array.fromBase64(b64); // native: cheap on the free plan's CPU budget
  const bin = atob(b64);
  const out = new Uint8Array(bin.length);
  for (let i = 0; i < bin.length; i++) out[i] = bin.charCodeAt(i);
  return out;
}

export { buildPayload, decide };
