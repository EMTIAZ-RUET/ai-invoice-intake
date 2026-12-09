// Port of invoice_intake/core/pipeline.py: one document in, one decision out.
// Cascade: two models from different vendors read in parallel; if they disagree, a third breaks the tie.
// Then the deterministic checks run, then the duplicate guards.
import { combine, disagreements } from "./consensus.js";
import { buildMessages, normalizeExtraction, parseJson } from "./extract.js";
import { normalizeInvoiceNumber } from "./normalize.js";
import { matchPartner } from "./partners.js";
import { buildPayload, checkRecord, decide, issue } from "./validate.js";
import { fixed, pyRepr, pyStr, round } from "./py.js";

export const DEFAULT_MODELS = ["deepseek/deepseek-v4.1-flash", "zhipu/glm-5.3-flash", "minimax/minimax-m3"];
const A4_SHORT_EDGE_INCHES = 8.27;

/** Resolution of a scanned document, assuming A4. null for text-layer PDFs (vector, no scan). */
export function estimatedDpi(doc) {
  if (doc.source_kind === "pdf_text") return null;
  return Math.min(...doc.page_sizes.map(([w, h]) => Math.min(w, h))) / A4_SHORT_EDGE_INCHES;
}

/** One model, one document. chat(model, messages) -> {content, usage}. */
export async function extractWithModel(doc, model, chat) {
  const result = { model, raw: null, normalized: null, usage: null, error: null };
  try {
    const response = await chat(model, buildMessages(doc));
    result.usage = response.usage;
    result.raw = parseJson(response.content);
    result.normalized = normalizeExtraction(result.raw);
  } catch (e) { // every failure becomes a reviewable error, never a crash
    result.error = `${e.name || "Error"}: ${e.message}`.slice(0, 500);
  }
  return result;
}

export async function runExtractions(doc, models, chat) {
  const results = await Promise.all(models.slice(0, 2).map((m) => extractWithModel(doc, m, chat)));
  let ok = results.filter((r) => r.normalized);
  let needsTiebreak = ok.length < 2 || disagreements(combine(ok).agreement).length > 0;
  for (const extra of models.slice(2)) {
    if (!needsTiebreak) break;
    results.push(await extractWithModel(doc, extra, chat));
    ok = results.filter((r) => r.normalized);
    needsTiebreak = ok.length < 2;
  }
  return results;
}

export function duplicateIssues(record, partnerCode, sha256, registered, seenHashes) {
  const issues = [];
  if (seenHashes.has(sha256)) issues.push(issue("DUPLICATE_FILE", "block", "this exact file was already processed"));
  const number = normalizeInvoiceNumber(record.invoice_number ?? null);
  const accId = (reg) => ("accounting_id" in reg ? pyStr(reg.accounting_id) : "pending");
  for (const reg of registered) {
    const samePartner = (reg.partner_code ?? null) === partnerCode;
    if (samePartner && normalizeInvoiceNumber(reg.invoice_number ?? null) === number) {
      issues.push(issue("DUPLICATE_INVOICE", "block",
        `${pyStr(partnerCode)} ${number} is already registered or in review (${accId(reg)}) - registering it again would pay it twice`,
        "invoice_number"));
      break;
    }
    if (samePartner && (reg.total_amount ?? null) === (record.total_amount ?? null) && (reg.issue_date ?? null) === (record.issue_date ?? null)) {
      issues.push(issue("POSSIBLE_DUPLICATE", "review",
        `same supplier, issue date and total as ${pyStr(reg.invoice_number ?? null)} (${accId(reg)}) but a different number`,
        "invoice_number"));
    }
  }
  return issues;
}

/**
 * opts: { partners, registered, seenHashes, today ('YYYY-MM-DD'|null), extractions, requireCrossCheck,
 *         policy ('majority'|'strict'), minScanDpi }
 */
export function process(doc, opts) {
  const { partners, extractions, registered = [], seenHashes = new Set(), today = null,
    requireCrossCheck = true, policy = "majority", minScanDpi = 90 } = opts;
  const ok = extractions.filter((e) => e.normalized);
  const base = {
    filename: doc.filename, sha256: doc.sha256, source_kind: doc.source_kind, page_count: doc.page_sizes.length,
    extractions: extractions.map((e) => ({ model: e.model, raw: e.raw, usage: e.usage, error: e.error })),
    usage: summarizeUsage(extractions),
  };
  if (!ok.length) {
    const failed = issue("EXTRACTION_FAILED", "block",
      "no model returned a usable result: " + extractions.map((e) => pyStr(e.error)).join("; "));
    return { ...base, decision: decide([failed]), issues: [failed], record: null, payload: null, partner: null, agreement: {} };
  }

  const combined = combine(ok);
  const record = combined.record;
  const partnerIssues = votePartner(ok, partners, record, combined.agreement);
  let [issues, partner] = checkRecord(record, partners, today);
  issues = issues.concat(partnerIssues);

  if (requireCrossCheck && ok.length < 2) {
    issues.push(issue("NOT_CROSS_CHECKED", "review", "only one model produced a result, so nothing confirms it"));
  }
  for (const [field, info] of Object.entries(combined.agreement)) {
    if (info.votes === info.of || field === "supplier_name") continue;
    const majority = info.votes * 2 > info.of && !info.tied;
    if (policy === "majority" && majority && info.votes >= 2) {
      issues.push(issue("MODEL_MAJORITY", "info", `${field}: ${info.votes}/${info.of} models agree; dissent ${pyRepr(info.dissent)}`, field));
    } else {
      issues.push(issue("MODEL_DISAGREEMENT", "review",
        `${field}: models disagree (${info.votes}/${info.of}); dissent ${pyRepr(info.dissent)}`, field));
    }
  }
  const dpi = estimatedDpi(doc);
  if (dpi !== null && dpi < minScanDpi) {
    issues.push(issue("LOW_RESOLUTION_SCAN", "review",
      `scan is about ${fixed(dpi, 0)} dpi (minimum ${fixed(minScanDpi, 0)}): small print may be misread even when ` +
      "the AI models agree - compare the invoice number with the paper, or rescan at 200 dpi or more"));
  }
  for (const note of combined.description_notes) issues.push(issue("DESCRIPTION_VARIANT", "info", note));

  issues = issues.concat(duplicateIssues(record, partner.partner_code, doc.sha256, registered, seenHashes));
  return {
    ...base,
    decision: decide(issues),
    issues,
    record,
    payload: buildPayload(record, partner.partner_code),
    partner: { partner_code: partner.partner_code, method: partner.method, confident: partner.confident, notes: partner.notes },
    agreement: combined.agreement,
  };
}

/** Vote on which partner each model's reading resolves to, not on the raw registration number. */
export function votePartner(ok, partners, record, agreement) {
  const matches = ok.map((e) => [e.model, e.normalized, matchPartner(e.normalized.supplier_name, e.normalized.registration_no, partners)]);
  const issues = [];
  const codes = new Set(matches.map(([, , m]) => m.partner_code).filter((c) => c));
  const conflicts = matches.filter(([, , m]) => m.method === "conflict").map(([model]) => model);
  if (conflicts.length) {
    issues.push(issue("PARTNER_CONFLICT", "review", `${conflicts.join(", ")}: registration no. and name point to different partners`, "partner_code"));
  }
  if (codes.size !== 1) return issues;
  const [code] = codes;
  const confirming = matches.find(([, , m]) => m.partner_code === code && m.confident);
  if (confirming) record.registration_no = confirming[1].registration_no;
  const reads = {};
  for (const [model, n] of matches) reads[model] = n.registration_no ?? null;
  delete agreement.registration_no;
  const dissent = {};
  for (const [model, , m] of matches) if (m.partner_code !== code) dissent[model] = m.partner_code;
  agreement.partner_code = {
    votes: matches.filter(([, , m]) => m.partner_code === code).length, of: matches.length, tied: false,
    dissent, registration_no_reads: reads,
  };
  return issues;
}

export function summarizeUsage(extractions) {
  const usages = extractions.map((e) => e.usage).filter((u) => u && Object.keys(u).length);
  const known = usages.filter((u) => u.usd !== null && u.usd !== undefined).map((u) => u.usd);
  return {
    calls: extractions.length,
    tokens_in: usages.reduce((s, u) => s + u.tokens_in, 0),
    tokens_out: usages.reduce((s, u) => s + u.tokens_out, 0),
    usd_known: round(known.reduce((s, x) => s + x, 0), 6),
    usd_complete: known.length === usages.length,
    max_latency_s: usages.length ? Math.max(...usages.map((u) => u.latency_s)) : 0,
  };
}
