// The Cloudflare (JavaScript) core must give exactly the same answers as the Python app.
// Fixtures come from: python scripts/make_parity_fixtures.py  (Python's own outputs, no AI calls).
import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { PROMPT, TEXT_LAYER_HINT } from "../src/core/prompt.js";
import { comparableText, normalizeInvoiceNumber, parseDate, taxCodeForRate, toInt } from "../src/core/normalize.js";
import { matchPartner, normalizeName } from "../src/core/partners.js";
import { normalizeExtraction } from "../src/core/extract.js";
import { buildPayload, checkRecord, decide, expectedTax } from "../src/core/validate.js";
import { process } from "../src/core/pipeline.js";
import { createInvoice, newLedger } from "../src/core/accounting.js";

const F = JSON.parse(readFileSync(new URL("./fixtures/parity.json", import.meta.url), "utf8"));
const U = F.units;

const attempt = (fn, v) => {
  try { return { ok: fn(v) }; } catch (e) { return { error: e.message }; }
};

test("the AI instructions are the same as in Python", () => {
  assert.equal(PROMPT, F.prompt);
  assert.equal(TEXT_LAYER_HINT, F.text_layer_hint);
});

test("amounts, dates, tax codes and text keys", () => {
  for (const c of U.to_int) assert.deepEqual(attempt(toInt, c.in), c.error !== undefined ? { error: c.error } : { ok: c.ok }, `to_int ${JSON.stringify(c.in)}`);
  for (const c of U.parse_date) assert.deepEqual(attempt(parseDate, c.in), c.error !== undefined ? { error: c.error } : { ok: c.ok }, `parse_date ${c.in}`);
  for (const c of U.tax_code_for_rate) assert.equal(taxCodeForRate(c.in), c.ok, `tax_code_for_rate ${c.in}`);
  for (const c of U.comparable_text) assert.equal(comparableText(c.in), c.ok);
  for (const c of U.normalize_invoice_number) assert.equal(normalizeInvoiceNumber(c.in), c.ok);
  for (const c of U.normalize_name) assert.equal(normalizeName(c.in), c.ok);
});

test("supplier matching", () => {
  for (const c of U.match_partner) assert.deepEqual(matchPartner(c.in[0], c.in[1], F.partners), c.ok, JSON.stringify(c.in));
});

test("odd AI answers are cleaned up the same way", () => {
  for (const c of U.normalize_extraction) assert.deepEqual(normalizeExtraction(c.in), c.ok);
});

test("checks on printed and edited invoices", () => {
  for (const c of U.check_record) {
    const [issues, partner] = checkRecord(c.record, F.partners, "2026-03-01");
    const got = {
      issues, partner, decision: decide(issues), payload: buildPayload(c.record, partner.partner_code),
      expected_tax: c.record.lines.every((l) => ["T10", "T08"].includes(l.tax_code) && l.amount !== null) ? expectedTax(c.record.lines) : null,
    };
    assert.deepEqual(got, c.ok, c.name);
  }
});

/** benchmark._as_extraction */
function asExtraction(row, model) {
  if (!row || row.error || row.raw === null) return { model, raw: null, normalized: null, usage: row?.usage ?? null, error: row?.error ?? "not run" };
  try {
    return { model, raw: row.raw, normalized: normalizeExtraction(row.raw), usage: row.usage, error: null };
  } catch (e) {
    return { model, raw: row.raw, normalized: null, usage: row.usage, error: e.message };
  }
}

test("every cached benchmark answer gives the same decision, issues, record and payload", () => {
  let n = 0;
  for (const run of F.runs) {
    for (const step of run.steps) {
      const extractions = step.extractions.map((key) => asExtraction(F.raws[key], key.split("|")[2]));
      const result = process(step.doc, {
        partners: F.partners, extractions, registered: structuredClone(step.registered), today: null,
        requireCrossCheck: step.require_cross_check, policy: F.policy, minScanDpi: F.min_scan_dpi,
      });
      const got = Object.fromEntries(Object.keys(step.expect).map((k) => [k, result[k]]));
      assert.deepEqual(got, step.expect, `${run.variant} ${run.models.join("+")} ${step.doc.filename}`);
      n++;
    }
  }
  assert.ok(n >= 400, `only ${n} cases`);
});

test("the accounting system answers exactly like accounting_api.py", () => {
  const ledger = newLedger();
  for (const c of F.accounting.requests) {
    const [status, body] = createInvoice(ledger, structuredClone(c.in), F.accounting.partners);
    assert.deepEqual({ status, body }, { status: c.status, body: c.body }, JSON.stringify(c.in).slice(0, 120));
  }
});
