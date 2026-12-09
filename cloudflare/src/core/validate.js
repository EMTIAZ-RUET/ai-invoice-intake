// Port of invoice_intake/core/validate.py: deterministic checks on an extracted invoice, and the decision.
// The same equalities the accounting system enforces (qty x price = amount, Σ lines = 小計, tax per rate rounded
// down, 小計 + 税 = 合計 = 御請求金額), plus identity, date and handwriting checks.
import { matchPartner } from "./partners.js";
import { isoDays } from "./normalize.js";
import { commas, pyRepr, pyStr, signedCommas, truthy } from "./py.js";

export const TAX_RATES = { T10: 0.10, T08: 0.08 };
const MAX_PAYMENT_TERM_DAYS = 180;
export const AUTO_REGISTER = "auto_register", NEEDS_REVIEW = "needs_review", DUPLICATE = "duplicate";

export const issue = (code, severity, message, field = null) => ({ code, severity, message, field });
const known = (code) => Object.prototype.hasOwnProperty.call(TAX_RATES, code);
const get = (o, k) => (o && o[k] !== undefined ? o[k] : null);

export function expectedTax(lines) {
  const byCode = {};
  for (const line of lines) byCode[line.tax_code] = (byCode[line.tax_code] || 0) + line.amount;
  const out = {};
  for (const [code, sub] of Object.entries(byCode)) out[code] = Math.floor(sub * TAX_RATES[code]);
  return out;
}

/** today: 'YYYY-MM-DD' or null. Returns [issues, partnerMatch]. */
export function checkRecord(record, partners, today = null) {
  const issues = [];
  const add = (...a) => issues.push(issue(...a));

  for (const problem of record.normalization_problems || []) add("UNREADABLE_VALUE", "review", problem);

  // --- identity
  const partner = matchPartner(get(record, "supplier_name"), get(record, "registration_no"), partners);
  if (partner.partner_code === null) add("PARTNER_NOT_MATCHED", "block", partner.notes.join("; "), "partner_code");
  else if (!partner.confident) add("PARTNER_UNCERTAIN", "review", partner.notes.join("; "), "partner_code");
  else if (partner.notes.length) add("PARTNER_NOTE", "info", partner.notes.join("; "), "partner_code");

  if (!truthy(get(record, "invoice_number"))) add("MISSING_INVOICE_NUMBER", "block", "invoice number not found", "invoice_number");
  const footer = get(record, "invoice_number_footer");
  if (truthy(footer) && truthy(record.invoice_number) && footer !== record.invoice_number) {
    add("INVOICE_NUMBER_INCONSISTENT", "review", `header says ${record.invoice_number}, footer says ${footer}`, "invoice_number");
  }

  // --- dates
  const issueD = get(record, "issue_date"), dueD = get(record, "due_date");
  if (!truthy(issueD)) add("MISSING_ISSUE_DATE", "block", "issue date could not be read", "issue_date");
  if (!truthy(dueD)) add("MISSING_DUE_DATE", "block", "due date could not be read", "due_date");
  if (truthy(issueD) && truthy(dueD)) {
    const dIssue = isoDays(issueD), dDue = isoDays(dueD);
    if (dDue < dIssue) add("DUE_BEFORE_ISSUE", "block", `due ${dueD} is before issue ${issueD}`, "due_date");
    else if (dDue - dIssue > MAX_PAYMENT_TERM_DAYS) add("UNUSUAL_PAYMENT_TERM", "review", `${dDue - dIssue} days between issue and due`, "due_date");
    if (today && dIssue > isoDays(today)) add("ISSUE_DATE_IN_FUTURE", "review", `issue date ${issueD} is after today`, "issue_date");
  }

  // --- lines
  const lines = truthy(get(record, "lines")) ? record.lines : [];
  if (!lines.length) add("NO_LINES", "block", "no line items found", "lines");
  lines.forEach((line, i) => {
    const desc = get(line, "description");
    const label = `line ${i + 1} (${truthy(desc) ? pyStr(desc) : "?"})`;
    if (get(line, "amount") === null) add("LINE_AMOUNT_MISSING", "block", `${label}: amount missing`, `lines[${i}].amount`);
    if (!truthy(desc)) add("LINE_DESCRIPTION_MISSING", "block", `${label}: description missing`, `lines[${i}].description`);
    if (!truthy(get(line, "unit"))) add("LINE_UNIT_MISSING", "block", `${label}: unit missing (API requires it)`, `lines[${i}].unit`);
    if (!known(get(line, "tax_code"))) add("LINE_TAX_CODE_UNKNOWN", "block", `${label}: tax rate not determinable`, `lines[${i}].tax_code`);
    const qty = get(line, "quantity"), price = get(line, "unit_price"), amt = get(line, "amount");
    if (qty !== null && price !== null && amt !== null && qty * price !== amt) {
      add("LINE_ARITHMETIC", "review", `${label}: ${qty} x ${price} = ${qty * price}, printed ${amt}`, `lines[${i}].amount`);
    }
    if ((qty === null) !== (price === null)) {
      add("LINE_PARTIAL_QTY_PRICE", "review", `${label}: only one of quantity / unit price was read`, `lines[${i}]`);
    }
    if (amt !== null && amt < 0) add("NEGATIVE_LINE", "info", `${label}: negative amount ${amt} (discount)`, `lines[${i}].amount`);
  });

  const computable = lines.length > 0 && lines.every((l) => get(l, "amount") !== null && known(get(l, "tax_code")));

  // --- totals
  const subtotal = get(record, "subtotal"), tax = get(record, "tax_amount"), total = get(record, "total_amount");
  const headerTotal = get(record, "header_total");
  for (const [name, value] of [["subtotal", subtotal], ["tax_amount", tax], ["total_amount", total]]) {
    if (value === null) add("MISSING_TOTAL", "block", `${name} could not be read`, name);
  }
  if (computable) {
    const lineSum = lines.reduce((s, l) => s + l.amount, 0);
    if (subtotal !== null && lineSum !== subtotal) {
      add("SUBTOTAL_MISMATCH", "review", `lines sum to ${commas(lineSum)}, printed subtotal ${commas(subtotal)}`, "subtotal");
    }
    const byCode = expectedTax(lines);
    const calcTax = Object.values(byCode).reduce((s, v) => s + v, 0);
    if (tax !== null && calcTax !== tax) {
      add("TAX_MISMATCH", "review",
        `tax recalculated per rate, rounded down = ${commas(calcTax)} ${pyRepr(byCode)}, printed ${commas(tax)}`, "tax_amount");
    }
    for (const row of truthy(get(record, "tax_breakdown")) ? record.tax_breakdown : []) {
      const code = get(row, "tax_code");
      if (code !== null && code in byCode && get(row, "tax_amount") !== null && row.tax_amount !== byCode[code]) {
        add("TAX_BREAKDOWN_MISMATCH", "review", `${code}: recalculated ${commas(byCode[code])}, printed ${commas(row.tax_amount)}`, "tax_amount");
      }
    }
  }
  if (subtotal !== null && tax !== null && total !== null && subtotal + tax !== total) {
    add("TOTAL_MISMATCH", "review",
      `subtotal ${commas(subtotal)} + tax ${commas(tax)} = ${commas(subtotal + tax)}, but printed total is ${commas(total)} ` +
      `(difference ${signedCommas(total - subtotal - tax)} JPY)`, "total_amount");
  }
  if (headerTotal !== null && total !== null && headerTotal !== total) {
    add("HEADER_TOTAL_MISMATCH", "review", `boxed 御請求金額 ${commas(headerTotal)} differs from 合計 ${commas(total)}`, "total_amount");
  }

  // --- handwriting
  for (const note of truthy(get(record, "annotations")) ? record.annotations : []) {
    const field = get(note, "affects_field");
    if (!["none", "", null].includes(field)) {
      const proposed = get(note, "proposed_value");
      add("HANDWRITTEN_CHANGE", "review",
        `handwritten '${pyStr(note.text)}' may change ${pyStr(field)}` + (truthy(proposed) ? ` to ${pyStr(proposed)}` : ""), field);
    } else {
      add("HANDWRITTEN_NOTE", "info", `handwritten/stamped '${pyStr(note.text)}' (not used as data)`);
    }
  }
  return [issues, partner];
}

/** Map the record onto the accounting API's POST /invoices body. */
export function buildPayload(record, partnerCode) {
  return {
    partner_code: partnerCode,
    invoice_number: get(record, "invoice_number"),
    issue_date: get(record, "issue_date"),
    due_date: get(record, "due_date"),
    currency: "JPY",
    lines: (truthy(get(record, "lines")) ? record.lines : []).map((l) => ({
      description: get(l, "description"), quantity: get(l, "quantity"), unit: get(l, "unit"),
      unit_price: get(l, "unit_price"), amount: get(l, "amount"), tax_code: get(l, "tax_code"),
    })),
    subtotal: get(record, "subtotal"),
    tax_amount: get(record, "tax_amount"),
    total_amount: get(record, "total_amount"),
  };
}

export function decide(issues) {
  if (issues.some((i) => i.code.startsWith("DUPLICATE") && i.severity === "block")) return DUPLICATE;
  if (issues.some((i) => i.severity === "block" || i.severity === "review")) return NEEDS_REVIEW;
  return AUTO_REGISTER;
}
