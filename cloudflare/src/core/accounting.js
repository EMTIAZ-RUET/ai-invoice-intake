// Port of accounting_api.py (the mock accounting system), used by the Cloudflare version.
// Same checks, same error codes, same HTTP statuses. The ledger is passed in so the server can keep it in D1.
import { isRealDate } from "./normalize.js";

export const TAX_RATES = { T10: 0.10, T08: 0.08 };
const DATE_PATTERN = /^\d{4}-\d{2}-\d{2}$/;
const STATUS_BY_CODE = {
  UNAUTHORIZED: 401, PARTNER_NOT_FOUND: 400, UNKNOWN_TAX_CODE: 400, DUE_DATE_BEFORE_ISSUE_DATE: 400,
  DUPLICATE_INVOICE: 409, AMOUNT_MISMATCH: 422, VALIDATION_ERROR: 422, NOT_FOUND: 404,
};

export const newLedger = () => ({ records: [] });
const error = (code, message, details = null) => ({ code, message, details });
const isInt = (v) => typeof v === "number" && Number.isInteger(v);
const isStr = (v) => typeof v === "string";
const isDict = (v) => v !== null && typeof v === "object" && !Array.isArray(v);
const get = (o, k) => (o[k] === undefined ? null : o[k]);
const realDate = (s) => { const [y, m, d] = s.split("-").map(Number); return isRealDate(y, m, d); };

function checkShape(payload) {
  if (!isDict(payload)) return error("VALIDATION_ERROR", "Request body must be a JSON object");
  for (const field of ["partner_code", "invoice_number", "issue_date", "due_date"]) {
    if (!isStr(payload[field]) || !payload[field]) return error("VALIDATION_ERROR", `'${field}' must be a non-empty string`);
  }
  for (const field of ["issue_date", "due_date"]) {
    if (!DATE_PATTERN.test(payload[field])) return error("VALIDATION_ERROR", `'${field}' must be formatted as YYYY-MM-DD`, { received: payload[field] });
    if (!realDate(payload[field])) return error("VALIDATION_ERROR", `'${field}' is not a real date`, { received: payload[field] });
  }
  const currency = "currency" in payload ? payload.currency : "JPY";
  if (currency !== "JPY") return error("VALIDATION_ERROR", "Only JPY is supported", { received: get(payload, "currency") });
  for (const field of ["subtotal", "tax_amount", "total_amount"]) {
    if (!isInt(payload[field])) {
      return error("VALIDATION_ERROR", `'${field}' must be an integer amount in JPY (no decimals)`, { received: get(payload, field) });
    }
  }
  const lines = payload.lines;
  if (!Array.isArray(lines) || !lines.length) return error("VALIDATION_ERROR", "'lines' must contain at least one entry");
  for (const [i, item] of lines.entries()) {
    if (!isDict(item)) return error("VALIDATION_ERROR", `lines[${i}] must be an object`);
    if (!isStr(item.description) || !item.description) return error("VALIDATION_ERROR", `lines[${i}].description is required`);
    if (!isStr(item.unit) || !item.unit) return error("VALIDATION_ERROR", `lines[${i}].unit is required`);
    if (!isInt(item.amount)) return error("VALIDATION_ERROR", `lines[${i}].amount must be an integer amount in JPY`, { received: get(item, "amount") });
    if (!isStr(item.tax_code)) return error("VALIDATION_ERROR", `lines[${i}].tax_code is required`);
    for (const optional of ["quantity", "unit_price"]) {
      if (get(item, optional) !== null && !isInt(item[optional])) {
        return error("VALIDATION_ERROR", `lines[${i}].${optional} must be an integer or null`, { received: get(item, optional) });
      }
    }
  }
  return null;
}

function checkBusinessRules(payload, partners) {
  if (!partners.some((p) => p.partner_code === payload.partner_code)) {
    return error("PARTNER_NOT_FOUND", `Unknown partner code: ${payload.partner_code}`, { partner_code: payload.partner_code });
  }
  const unknown = [...new Set(payload.lines.map((i) => i.tax_code).filter((c) => !(c in TAX_RATES)))].sort();
  if (unknown.length) {
    return error("UNKNOWN_TAX_CODE", `Unknown tax code(s): ${unknown.join(", ")}`, { unknown_tax_codes: unknown, known: Object.keys(TAX_RATES).sort() });
  }
  if (payload.due_date < payload.issue_date) {
    return error("DUE_DATE_BEFORE_ISSUE_DATE", "due_date is earlier than issue_date", { issue_date: payload.issue_date, due_date: payload.due_date });
  }
  const expectedSubtotal = payload.lines.reduce((s, i) => s + i.amount, 0);
  if (payload.subtotal !== expectedSubtotal) {
    return error("AMOUNT_MISMATCH", "subtotal does not match the sum of the line amounts",
      { expected_subtotal: expectedSubtotal, received_subtotal: payload.subtotal });
  }
  const subtotalByCode = {};
  for (const i of payload.lines) subtotalByCode[i.tax_code] = (subtotalByCode[i.tax_code] || 0) + i.amount;
  const taxByCode = {};
  for (const [code, sub] of Object.entries(subtotalByCode)) taxByCode[code] = Math.floor(sub * TAX_RATES[code]);
  const expectedTax = Object.values(taxByCode).reduce((s, v) => s + v, 0);
  if (payload.tax_amount !== expectedTax) {
    return error("AMOUNT_MISMATCH", "tax_amount does not match the tax recalculated from the lines",
      { expected_tax: expectedTax, received_tax: payload.tax_amount, expected_tax_by_code: taxByCode });
  }
  const expectedTotal = expectedSubtotal + expectedTax;
  if (payload.total_amount !== expectedTotal) {
    return error("AMOUNT_MISMATCH", "total_amount does not match the amount recalculated from the lines",
      { expected_total: expectedTotal, received_total: payload.total_amount, expected_tax_by_code: taxByCode });
  }
  return null;
}

/** POST /invoices. Returns [status, body]; on success the new record is appended to ledger.records. */
export function createInvoice(ledger, payload, partners) {
  let err = checkShape(payload);
  if (err) return [STATUS_BY_CODE[err.code], { success: false, data: null, error: err }];
  if (ledger.records.some((r) => r.partner_code === payload.partner_code && r.invoice_number === payload.invoice_number)) {
    err = error("DUPLICATE_INVOICE", "This invoice number is already registered for this partner",
      { partner_code: payload.partner_code, invoice_number: payload.invoice_number });
    return [409, { success: false, data: null, error: err }];
  }
  err = checkBusinessRules(payload, partners);
  if (err) return [STATUS_BY_CODE[err.code], { success: false, data: null, error: err }];
  const record = {
    accounting_id: `ACC-${String(ledger.records.length + 1).padStart(4, "0")}`,
    partner_code: payload.partner_code, invoice_number: payload.invoice_number,
    issue_date: payload.issue_date, due_date: payload.due_date,
    subtotal: payload.subtotal, tax_amount: payload.tax_amount, total_amount: payload.total_amount,
    line_count: payload.lines.length,
  };
  ledger.records.push(record);
  return [201, { success: true, data: record, error: null }];
}
