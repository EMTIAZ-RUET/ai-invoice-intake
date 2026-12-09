// Small helpers that reproduce Python's text formatting, so messages match the Python app word for word.
// (The parity tests in cloudflare/test compare every message against the Python output.)

export class PyValueError extends Error {}

/** Python's repr() for the values that appear in messages: None, bool, int/float, str, list, dict. */
export function pyRepr(v) {
  if (v === null || v === undefined) return "None";
  if (v === true) return "True";
  if (v === false) return "False";
  if (typeof v === "number") return pyNum(v);
  if (typeof v === "string") return reprStr(v);
  if (Array.isArray(v)) return "[" + v.map(pyRepr).join(", ") + "]";
  if (typeof v === "object") return "{" + Object.entries(v).map(([k, x]) => `${reprStr(k)}: ${pyRepr(x)}`).join(", ") + "}";
  return String(v);
}

/** Python's str(): like repr, but strings stay as they are. */
export function pyStr(v) {
  return typeof v === "string" ? v : pyRepr(v);
}

function pyNum(n) {
  if (Number.isInteger(n)) return String(n);
  if (!Number.isFinite(n)) return Number.isNaN(n) ? "nan" : n > 0 ? "inf" : "-inf";
  let s = String(n);
  if (/e/.test(s)) s = s.replace(/e([+-])(\d)$/, "e$10$2"); // 1e-7 -> 1e-07
  return s;
}

const NON_PRINTABLE = /[\p{C}\p{Zl}\p{Zp}]|[\p{Zs}](?<! )/u;

function reprStr(s) {
  const quote = s.includes("'") && !s.includes('"') ? '"' : "'";
  let out = "";
  for (const ch of s) {
    if (ch === "\\") out += "\\\\";
    else if (ch === quote) out += "\\" + ch;
    else if (ch === "\n") out += "\\n";
    else if (ch === "\r") out += "\\r";
    else if (ch === "\t") out += "\\t";
    else if (ch !== " " && NON_PRINTABLE.test(ch)) {
      const cp = ch.codePointAt(0);
      out += cp < 0x100 ? "\\x" + hex(cp, 2) : cp < 0x10000 ? "\\u" + hex(cp, 4) : "\\U" + hex(cp, 8);
    } else out += ch;
  }
  return quote + out + quote;
}

const hex = (n, w) => n.toString(16).padStart(w, "0");

/** Python f"{n:,}" for integers. */
export function commas(n) {
  const s = Math.abs(n).toString().replace(/\B(?=(\d{3})+(?!\d))/g, ",");
  return (n < 0 ? "-" : "") + s;
}

/** Python f"{n:+,}". */
export function signedCommas(n) {
  return (n < 0 ? "-" : "+") + commas(Math.abs(n));
}

/** Python f"{x:.{d}f}" / round(x, d): exact value of the double, ties to even. */
export function fixed(x, d) {
  const exact = x.toFixed(Math.min(100, d + 60)); // exact decimal expansion of the double
  const [whole, frac = ""] = exact.split(".");
  const rest = frac.slice(d);
  if (/^50*$/.test(rest)) {
    const kept = whole + (d ? "." + frac.slice(0, d) : "");
    const lastDigit = Number((d ? frac[d - 1] : whole[whole.length - 1]) || 0);
    if (lastDigit % 2 === 0) return negZero(kept);
  }
  return negZero(x.toFixed(d));
}

const negZero = (s) => (/^-0(\.0+)?$/.test(s) ? s.slice(1) : s);

/** Python round(x) for floats: ties to even. */
export function roundHalfEven(x) {
  const f = Math.floor(x);
  const diff = x - f;
  if (diff > 0.5) return f + 1;
  if (diff < 0.5) return f;
  return f % 2 === 0 ? f : f + 1;
}

/** Python round(x, d) returning a number. */
export function round(x, d) {
  return Number(fixed(x, d));
}

/** Python truthiness. */
export function truthy(v) {
  if (v === null || v === undefined || v === false || v === 0 || v === "") return false;
  if (Array.isArray(v)) return v.length > 0;
  if (typeof v === "object") return Object.keys(v).length > 0;
  return true;
}

/** difflib.SequenceMatcher(None, a, b).ratio() (no junk; inputs here are short names). */
export function sequenceRatio(a, b) {
  const A = Array.from(a), B = Array.from(b);
  const la = A.length, lb = B.length;
  if (la + lb === 0) return 1.0;
  const b2j = new Map();
  B.forEach((ch, j) => { if (!b2j.has(ch)) b2j.set(ch, []); b2j.get(ch).push(j); });
  if (lb >= 200) { // CPython's "popular element" heuristic
    const ntest = Math.floor(lb / 100) + 1;
    for (const [ch, idx] of [...b2j]) if (idx.length > ntest) b2j.delete(ch);
  }
  const longest = (alo, ahi, blo, bhi) => {
    let besti = alo, bestj = blo, bestsize = 0, j2len = new Map();
    for (let i = alo; i < ahi; i++) {
      const next = new Map();
      for (const j of b2j.get(A[i]) || []) {
        if (j < blo) continue;
        if (j >= bhi) break;
        const k = (j2len.get(j - 1) || 0) + 1;
        next.set(j, k);
        if (k > bestsize) { besti = i - k + 1; bestj = j - k + 1; bestsize = k; }
      }
      j2len = next;
    }
    while (besti > alo && bestj > blo && A[besti - 1] === B[bestj - 1]) { besti--; bestj--; bestsize++; }
    while (besti + bestsize < ahi && bestj + bestsize < bhi && A[besti + bestsize] === B[bestj + bestsize]) bestsize++;
    return [besti, bestj, bestsize];
  };
  let matches = 0;
  const queue = [[0, la, 0, lb]];
  while (queue.length) {
    const [alo, ahi, blo, bhi] = queue.pop();
    const [i, j, k] = longest(alo, ahi, blo, bhi);
    if (k) {
      matches += k;
      if (alo < i && blo < j) queue.push([alo, i, blo, j]);
      if (i + k < ahi && j + k < bhi) queue.push([i + k, ahi, j + k, bhi]);
    }
  }
  return (2.0 * matches) / (la + lb);
}
