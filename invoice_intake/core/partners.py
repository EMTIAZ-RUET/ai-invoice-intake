"""Match the supplier printed on the invoice to the accounting system's partner master.

Two independent signals:
  1. the qualified-invoice registration number (登録番号, T + 13 digits) -- an exact key
  2. the printed company name against the master's name + aliases

Auto-registration requires both to point to the same partner. A registration-number
match with a name that matches nobody is accepted (names are printed in many forms),
but a name that matches a *different* partner is a conflict for a human.
"""

from __future__ import annotations

import difflib
import re
from dataclasses import dataclass, field

from .normalize import nfkc

CORPORATE_AFFIXES = ("株式会社", "有限会社", "合同会社", "合資会社", "(株)", "(有)", "㈱", "㈲")


def normalize_name(name: str | None) -> str:
    text = nfkc(name or "")
    for affix in CORPORATE_AFFIXES:
        text = text.replace(nfkc(affix), "")
    return re.sub(r"[\s・.,、]", "", text).lower()


def normalize_reg_no(value: str | None) -> str:
    text = re.sub(r"[^0-9T]", "", nfkc(value or "").upper())
    return text


@dataclass
class PartnerMatch:
    partner_code: str | None
    method: str  # "registration_no+name", "registration_no", "name", "fuzzy_name", "none"
    confident: bool
    notes: list[str] = field(default_factory=list)


def match_partner(supplier_name: str | None, registration_no: str | None, partners: list[dict]) -> PartnerMatch:
    by_reg = None
    reg = normalize_reg_no(registration_no)
    if reg:
        by_reg = next((p for p in partners if normalize_reg_no(p.get("registration_no")) == reg), None)

    target = normalize_name(supplier_name)
    by_name = None
    if target:
        for partner in partners:
            names = [partner["name"], *partner.get("aliases", [])]
            if any(normalize_name(n) == target for n in names):
                by_name = partner
                break

    if by_reg and by_name:
        if by_reg["partner_code"] == by_name["partner_code"]:
            return PartnerMatch(by_reg["partner_code"], "registration_no+name", True)
        return PartnerMatch(
            None, "conflict", False,
            [f"registration no. matches {by_reg['partner_code']} but name matches {by_name['partner_code']}"],
        )
    if by_reg:
        return PartnerMatch(
            by_reg["partner_code"], "registration_no", True,
            [f"name '{supplier_name}' not in master names/aliases; matched on registration no."],
        )
    if by_name:
        if reg:
            return PartnerMatch(
                by_name["partner_code"], "name", False,
                [f"name matches {by_name['partner_code']} but registration no. {registration_no} differs from master"],
            )
        return PartnerMatch(by_name["partner_code"], "name", False, ["no registration no. read; matched on name only"])

    # Fuzzy fallback: only ever a suggestion for the reviewer, never auto.
    best, best_score = None, 0.0
    for partner in partners:
        for name in [partner["name"], *partner.get("aliases", [])]:
            score = difflib.SequenceMatcher(None, target, normalize_name(name)).ratio()
            if score > best_score:
                best, best_score = partner, score
    if best and best_score >= 0.75:
        return PartnerMatch(
            None, "fuzzy_name", False,
            [f"closest master entry {best['partner_code']} {best['name']} (similarity {best_score:.2f}) - confirm"],
        )
    return PartnerMatch(None, "none", False, [f"supplier '{supplier_name}' ({registration_no}) is not in the partner master"])
