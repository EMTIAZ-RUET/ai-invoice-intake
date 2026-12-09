// Port of invoice_intake/core/consensus.py: combine independent readings from several AI models.
import { comparableText } from "./normalize.js";
import { truthy } from "./py.js";

export const VOTED_FIELDS = ["registration_no", "invoice_number", "issue_date", "due_date", "header_total",
  "subtotal", "tax_amount", "total_amount"];

const lineKey = (lines) => JSON.stringify(lines.map((l) => [l.quantity, l.unit_price, l.amount, l.tax_code]));
const keyOf = (v) => JSON.stringify(v === undefined ? null : v);
const val = (r, f) => (r[f] === undefined ? null : r[f]);

/** Counter(values).most_common(1) + whether the top count is shared. values are compared by JSON key. */
function vote(keys) {
  const counts = new Map();
  for (const k of keys) counts.set(k, (counts.get(k) || 0) + 1);
  let value = null, votes = 0;
  for (const [k, c] of counts) if (c > votes) { value = k; votes = c; }
  const tied = [...counts.values()].filter((c) => c === votes).length > 1;
  return { value, votes, tied };
}

/** extractions: [{model, normalized}, ...] (successful ones only). */
export function combine(extractions) {
  if (!extractions.length) throw new Error("no successful extraction to combine");
  const records = extractions.map((e) => e.normalized);
  const models = extractions.map((e) => e.model);
  const n = records.length;
  const agreement = {};

  const lineKeys = records.map((r) => lineKey(r.lines));
  const lv = vote(lineKeys);
  const winner = lineKeys.indexOf(lv.value);
  const merged = { ...records[winner] };
  agreement.lines = {
    votes: lv.votes, of: n, tied: lv.tied,
    dissent: models.filter((_, i) => lineKeys[i] !== lv.value),
  };

  for (const field of VOTED_FIELDS) {
    const keys = records.map((r) => keyOf(val(r, field)));
    const v = vote(keys);
    const value = JSON.parse(v.value);
    merged[field] = value;
    const dissent = {};
    records.forEach((r, i) => { if (keys[i] !== v.value) dissent[models[i]] = val(r, field); });
    agreement[field] = { votes: v.votes, of: n, tied: v.tied, dissent };
  }

  // Supplier name: compare loosely, keep the winning group's spelling.
  const names = records.map((r) => comparableText(r.supplier_name));
  const nv = vote(names);
  merged.supplier_name = records[names.indexOf(nv.value)].supplier_name;
  agreement.supplier_name = { votes: nv.votes, of: n, tied: nv.tied, dissent: {} };

  const descriptionNotes = [];
  records.forEach((r, i) => {
    if (lineKeys[i] !== lv.value) return;
    const len = Math.min(r.lines.length, merged.lines.length);
    for (let j = 0; j < len; j++) {
      const a = r.lines[j], b = merged.lines[j];
      if (comparableText(a.description) !== comparableText(b.description)) {
        descriptionNotes.push(`${models[i]}: '${a.description}' vs '${b.description}'`);
      }
    }
  });

  // One entry per changed field (two readers often transcribe the same scribble slightly differently);
  // plain notes/stamps (affects_field "none") stay one per distinct text.
  const byKey = new Map();
  records.forEach((r, i) => {
    for (const note of r.annotations || []) {
      const field = note.affects_field || "none";
      const key = field === "none" ? "text:" + comparableText(note.text) : "field:" + field;
      if (!byKey.has(key)) byKey.set(key, { ...note, reported_by: models[i] });
      else if (comparableText(note.text) !== comparableText(byKey.get(key).text)) {
        const kept = byKey.get(key);
        kept.text = `${kept.text} / ${note.text}`;
        kept.reported_by = `${kept.reported_by}, ${models[i]}`;
        if (!truthy(kept.proposed_value)) kept.proposed_value = val(note, "proposed_value");
      }
    }
  });
  merged.annotations = [...byKey.values()];
  merged.normalization_problems = [...new Set(records.flatMap((r) => r.normalization_problems || []))].sort();
  return { record: merged, agreement, models, description_notes: descriptionNotes };
}

/** Fields where not every model returned the same value. */
export function disagreements(agreement) {
  return Object.entries(agreement).filter(([, info]) => info.votes < info.of).map(([f]) => f);
}
