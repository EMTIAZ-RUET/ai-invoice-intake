// Port of invoice_intake/core/partners.py: registration number + name against the partner master.
import { fixed, sequenceRatio } from "./py.js";
import { nfkc } from "./normalize.js";

const CORPORATE_AFFIXES = ["株式会社", "有限会社", "合同会社", "合資会社", "(株)", "(有)", "㈱", "㈲"];

export function normalizeName(name) {
  let text = nfkc(name || "");
  for (const affix of CORPORATE_AFFIXES) text = text.replaceAll(nfkc(affix), "");
  return text.replace(/[\s・.,、]/gu, "").toLowerCase();
}

export function normalizeRegNo(value) {
  return nfkc(value || "").toUpperCase().replace(/[^0-9T]/g, "");
}

const match = (partner_code, method, confident, notes = []) => ({ partner_code, method, confident, notes });

export function matchPartner(supplierName, registrationNo, partners) {
  let byReg = null;
  const reg = normalizeRegNo(registrationNo);
  if (reg) byReg = partners.find((p) => normalizeRegNo(p.registration_no) === reg) || null;

  const target = normalizeName(supplierName);
  let byName = null;
  if (target) {
    byName = partners.find((p) => [p.name, ...(p.aliases || [])].some((n) => normalizeName(n) === target)) || null;
  }
  const shown = (v) => (v === null || v === undefined ? "None" : v);

  if (byReg && byName) {
    if (byReg.partner_code === byName.partner_code) return match(byReg.partner_code, "registration_no+name", true);
    return match(null, "conflict", false,
      [`registration no. matches ${byReg.partner_code} but name matches ${byName.partner_code}`]);
  }
  if (byReg) {
    return match(byReg.partner_code, "registration_no", true,
      [`name '${shown(supplierName)}' not in master names/aliases; matched on registration no.`]);
  }
  if (byName) {
    if (reg) {
      return match(byName.partner_code, "name", false,
        [`name matches ${byName.partner_code} but registration no. ${shown(registrationNo)} differs from master`]);
    }
    return match(byName.partner_code, "name", false, ["no registration no. read; matched on name only"]);
  }
  // Fuzzy fallback: only ever a suggestion for the reviewer, never auto.
  let best = null, bestScore = 0.0;
  for (const p of partners) {
    for (const n of [p.name, ...(p.aliases || [])]) {
      const score = sequenceRatio(target, normalizeName(n));
      if (score > bestScore) { best = p; bestScore = score; }
    }
  }
  if (best && bestScore >= 0.75) {
    return match(null, "fuzzy_name", false,
      [`closest master entry ${best.partner_code} ${best.name} (similarity ${fixed(bestScore, 2)}) - confirm`]);
  }
  return match(null, "none", false,
    [`supplier '${shown(supplierName)}' (${shown(registrationNo)}) is not in the partner master`]);
}
