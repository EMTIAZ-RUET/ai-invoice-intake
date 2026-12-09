// Port of invoice_intake/core/extract.py: build the request, read the answer, turn it into a typed record.
import { PROMPT, TEXT_LAYER_HINT } from "./prompt.js";
import { NormalizationError, cleanText, normalizeInvoiceNumber, parseDate, taxCodeForRate, toInt } from "./normalize.js";
import { pyStr, truthy } from "./py.js";

/** doc: { text_layer: string|null, pages_b64: [base64 jpeg, ...] } */
export function buildMessages(doc) {
  let text = PROMPT;
  if (doc.text_layer) text += TEXT_LAYER_HINT.replace("{text}", doc.text_layer.slice(0, 20000));
  const content = [{ type: "text", text }];
  for (const page of doc.pages_b64) content.push({ type: "image_url", image_url: { url: `data:image/jpeg;base64,${page}` } });
  return [{ role: "user", content }];
}

/** Tolerant JSON parsing: strips code fences / prose, tolerates raw control characters in strings. */
export function parseJson(text) {
  const cleaned = text.trim().replace(/^```(?:json)?|```$/gm, "").trim();
  const start = cleaned.indexOf("{"), end = cleaned.lastIndexOf("}");
  if (start < 0 || end < 0) throw new Error("no JSON object in model output");
  return JSON.parse(escapeControlChars(cleaned.slice(start, end + 1)));
}

function escapeControlChars(s) { // what Python's json.loads(strict=False) accepts
  let out = "", inString = false, escaped = false;
  for (const ch of s) {
    if (inString) {
      if (escaped) escaped = false;
      else if (ch === "\\") escaped = true;
      else if (ch === '"') inString = false;
      else if (ch < " ") { out += "\\u" + ch.charCodeAt(0).toString(16).padStart(4, "0"); continue; }
    } else if (ch === '"') inString = true;
    out += ch;
  }
  return out;
}

const get = (obj, key) => (obj && obj[key] !== undefined ? obj[key] : null);
const isDict = (v) => v !== null && typeof v === "object" && !Array.isArray(v);

/** Raw transcription -> typed record. Problems are collected, not raised. */
export function normalizeExtraction(raw) {
  const problems = [];
  const amount = (value, label) => {
    try { return toInt(value); } catch (e) {
      if (!(e instanceof NormalizationError)) throw e;
      problems.push(`${label}: ${e.message}`);
      return null;
    }
  };
  const iso = (value, label) => {
    try { return parseDate(value); } catch (e) {
      if (!(e instanceof NormalizationError)) throw e;
      problems.push(`${label}: ${e.message}`);
      return null;
    }
  };
  const rows = (v) => (truthy(v) ? v : []);
  const needDict = (row) => {
    if (!isDict(row)) throw new TypeError(`'${pyType(row)}' object has no attribute 'get'`);
    return row;
  };

  const breakdown = rows(get(raw, "tax_breakdown")).map((row, i) => {
    needDict(row);
    return {
      tax_code: taxCodeForRate(get(row, "rate_percent")),
      rate_percent: get(row, "rate_percent"),
      taxable_amount: amount(get(row, "taxable_amount"), `tax_breakdown[${i}].taxable_amount`),
      tax_amount: amount(get(row, "tax_amount"), `tax_breakdown[${i}].tax_amount`),
    };
  });
  const singleCode = breakdown.length === 1 ? breakdown[0].tax_code : null;

  const lines = rows(get(raw, "lines")).map((row, i) => {
    needDict(row);
    return {
      description: cleanText(get(row, "description")),
      quantity: amount(get(row, "quantity"), `lines[${i}].quantity`),
      unit: cleanText(get(row, "unit")) || null,
      unit_price: amount(get(row, "unit_price"), `lines[${i}].unit_price`),
      amount: amount(get(row, "amount"), `lines[${i}].amount`),
      tax_code: taxCodeForRate(get(row, "tax_rate_percent")) || singleCode,
    };
  });

  let printedTax = null;
  if (breakdown.length && breakdown.every((b) => b.tax_amount !== null)) printedTax = breakdown.reduce((s, b) => s + b.tax_amount, 0);

  const annotations = [];
  for (const note of rows(get(raw, "handwritten_annotations"))) {
    if (!isDict(note)) continue;
    const field = get(note, "affects_field");
    annotations.push({
      text: cleanText(get(note, "text")),
      affects_field: cleanText(truthy(field) ? field : "none").toLowerCase(),
      proposed_value: get(note, "proposed_value"),
    });
  }

  const footer = get(raw, "invoice_number_footer");
  return {
    supplier_name: cleanText(get(raw, "supplier_name")),
    registration_no: cleanText(get(raw, "registration_no")) || null,
    invoice_number: normalizeInvoiceNumber(get(raw, "invoice_number")) || null,
    invoice_number_footer: truthy(footer) ? normalizeInvoiceNumber(footer) : null,
    issue_date: iso(get(raw, "issue_date"), "issue_date"),
    due_date: iso(get(raw, "due_date"), "due_date"),
    header_total: amount(get(raw, "header_total"), "header_total"),
    lines,
    subtotal: amount(get(raw, "subtotal"), "subtotal"),
    tax_breakdown: breakdown,
    tax_amount: printedTax,
    total_amount: amount(get(raw, "total"), "total"),
    annotations,
    normalization_problems: problems,
  };
}

function pyType(v) {
  if (v === null) return "NoneType";
  if (typeof v === "string") return "str";
  if (typeof v === "boolean") return "bool";
  if (typeof v === "number") return Number.isInteger(v) ? "int" : "float";
  if (Array.isArray(v)) return "list";
  return "dict";
}

export { pyStr };
