// Port of invoice_intake/core/normalize.py: the model copies values as printed; rules live here, in code.
import { PyValueError, pyRepr, pyStr, roundHalfEven, truthy } from "./py.js";

const ERAS = { "令和": 2018, "平成": 1988, "昭和": 1925, R: 2018, H: 1988, S: 1925 };
const NEGATIVE_MARKS = ["△", "▲", "-", "−", "ー", "－"];
const TAX_CODE_BY_RATE = { 10: "T10", 8: "T08" };

export class NormalizationError extends PyValueError {}

export const nfkc = (text) => text.normalize("NFKC");
const strip = (s) => s.replace(/^\s+|\s+$/gu, "");

/** '△30,000' -> -30000, '¥1,250' -> 1250, 1250.0 -> 1250. null stays null. */
export function toInt(value) {
  if (value === null || value === undefined) return null;
  if (typeof value === "boolean") throw new NormalizationError(`not an amount: ${pyRepr(value)}`);
  if (typeof value === "number") {
    if (!Number.isInteger(value)) throw new NormalizationError(`amount has decimals: ${pyRepr(value)}`);
    return value;
  }
  const text = strip(nfkc(pyStr(value)));
  if (["", "null", "None", "-", "—"].includes(text)) return null;
  const negative = NEGATIVE_MARKS.some((m) => text.startsWith(m)) || text.startsWith("(");
  let digits = text.replace(/[^\d.]/g, "");
  if (!digits) throw new NormalizationError(`not an amount: ${pyRepr(value)}`);
  const dot = digits.indexOf(".");
  if (dot >= 0) {
    const frac = digits.slice(dot + 1);
    if (frac.replace(/^0+|0+$/g, "")) throw new NormalizationError(`amount has decimals: ${pyRepr(value)}`);
    digits = digits.slice(0, dot);
    if (!digits) throw new PyValueError(`invalid literal for int() with base 10: ''`);
  }
  const number = Number(digits);
  return negative ? -number : number;
}

/** Copy-as-printed date -> 'YYYY-MM-DD'. Handles 2026年1月7日, 2026/01/18, 令和8年2月5日. */
export function parseDate(raw) {
  if (raw === null || raw === undefined || strip(pyStr(raw)) === "") throw new NormalizationError("date is missing");
  const text = strip(nfkc(pyStr(raw))).replaceAll(" ", "");
  const era = text.match(/^(令和|平成|昭和|[RHS])\.?(元|\d{1,2})[年./-](\d{1,2})[月./-](\d{1,2})日?$/);
  if (era) {
    const year = era[2] === "元" ? 1 : Number(era[2]);
    return iso(ERAS[era[1]] + year, Number(era[3]), Number(era[4]), raw);
  }
  const m = text.match(/^(\d{4})[年./-](\d{1,2})[月./-](\d{1,2})日?$/);
  if (m) return iso(Number(m[1]), Number(m[2]), Number(m[3]), raw);
  throw new NormalizationError(`unrecognised date format: ${pyRepr(raw)}`);
}

export function isRealDate(y, m, d) {
  if (y < 1 || y > 9999 || m < 1 || m > 12 || d < 1) return false;
  const dt = new Date(Date.UTC(2000, m - 1, d));
  dt.setUTCFullYear(y);
  return dt.getUTCFullYear() === y && dt.getUTCMonth() === m - 1 && dt.getUTCDate() === d;
}

function iso(y, m, d, raw) {
  if (!isRealDate(y, m, d)) throw new NormalizationError(`not a real date: ${pyRepr(raw)}`);
  return `${String(y).padStart(4, "0")}-${String(m).padStart(2, "0")}-${String(d).padStart(2, "0")}`;
}

/** 'YYYY-MM-DD' -> days since epoch (Python date.fromisoformat + subtraction). Throws like Python on bad input. */
export function isoDays(s) {
  const m = typeof s === "string" && s.match(/^(\d{4})-(\d{2})-(\d{2})$/);
  if (!m || !isRealDate(+m[1], +m[2], +m[3])) throw new PyValueError(`Invalid isoformat string: ${pyRepr(s)}`);
  const dt = new Date(Date.UTC(2000, +m[2] - 1, +m[3]));
  dt.setUTCFullYear(+m[1]);
  return Math.round(dt.getTime() / 86400000);
}

const FLOAT = /^[+-]?(\d+\.?\d*|\.\d+)([eE][+-]?\d+)?$/;

export function taxCodeForRate(rate) {
  if (rate === null || rate === undefined) return null;
  const s = strip(nfkc(pyStr(rate)).replaceAll("%", ""));
  if (!FLOAT.test(s)) return null;
  let number = Number(s);
  if (number < 1) number *= 100; // 0.1 -> 10
  return TAX_CODE_BY_RATE[roundHalfEven(number)] ?? null;
}

export function cleanText(value) {
  if (value === null || value === undefined) return "";
  return strip(nfkc(pyStr(value)).replace(/\s+/gu, " "));
}

/** Key for comparing descriptions across models: ignore spacing and width. */
export function comparableText(value) {
  return cleanText(value).toLowerCase().replace(/[\s・･()（）[\]]/gu, "");
}

export function normalizeInvoiceNumber(value) {
  return nfkc(pyStr(truthy(value) ? value : "")).replace(/\s+/gu, "").toUpperCase();
}
