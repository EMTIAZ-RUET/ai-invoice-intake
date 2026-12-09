"""Deterministic verification of an extracted invoice, and the automation decision.

Why these checks: a Japanese invoice prints the same money several times over --
qty x unit price = amount, sum(amounts) = 小計, floor(小計 per rate x rate) = 消費税,
小計 + 消費税 = 合計, and 合計 = the boxed 御請求金額 at the top. A misread digit almost
always breaks one of these equalities, so they catch OCR/LLM errors without a second
source of truth. They are also exactly the rules the accounting API enforces, so anything
that passes here will not bounce off AMOUNT_MISMATCH later.

What arithmetic cannot catch (a wrong date, a wrong invoice number, a misread supplier)
is covered by: cross-model agreement, the invoice number printed twice (header + footer),
registration number + name matching against the partner master, and date sanity rules.
"""

from __future__ import annotations

import math
from dataclasses import asdict, dataclass
from datetime import date

from .partners import PartnerMatch, match_partner

TAX_RATES = {"T10": 0.10, "T08": 0.08}
MAX_PAYMENT_TERM_DAYS = 180

AUTO_REGISTER = "auto_register"
NEEDS_REVIEW = "needs_review"
DUPLICATE = "duplicate"


@dataclass
class Issue:
    code: str
    severity: str  # "block" (cannot register as-is), "review" (human must confirm), "info"
    message: str
    field: str | None = None

    def to_dict(self):
        return asdict(self)


def expected_tax(lines: list[dict]) -> dict[str, int]:
    by_code: dict[str, int] = {}
    for line in lines:
        by_code[line["tax_code"]] = by_code.get(line["tax_code"], 0) + line["amount"]
    return {code: math.floor(sub * TAX_RATES[code]) for code, sub in by_code.items()}


def check_record(record: dict, partners: list[dict], today: date | None = None) -> tuple[list[Issue], PartnerMatch]:
    issues: list[Issue] = []
    add = lambda *a: issues.append(Issue(*a))  # noqa: E731

    for problem in record.get("normalization_problems", []):
        add("UNREADABLE_VALUE", "review", problem)

    # --- identity -----------------------------------------------------------------------
    partner = match_partner(record.get("supplier_name"), record.get("registration_no"), partners)
    if partner.partner_code is None:
        add("PARTNER_NOT_MATCHED", "block", "; ".join(partner.notes), "partner_code")
    elif not partner.confident:
        add("PARTNER_UNCERTAIN", "review", "; ".join(partner.notes), "partner_code")
    elif partner.notes:
        add("PARTNER_NOTE", "info", "; ".join(partner.notes), "partner_code")

    if not record.get("invoice_number"):
        add("MISSING_INVOICE_NUMBER", "block", "invoice number not found", "invoice_number")
    footer = record.get("invoice_number_footer")
    if footer and record.get("invoice_number") and footer != record["invoice_number"]:
        add("INVOICE_NUMBER_INCONSISTENT", "review",
            f"header says {record['invoice_number']}, footer says {footer}", "invoice_number")

    # --- dates --------------------------------------------------------------------------
    issue_d, due_d = record.get("issue_date"), record.get("due_date")
    if not issue_d:
        add("MISSING_ISSUE_DATE", "block", "issue date could not be read", "issue_date")
    if not due_d:
        add("MISSING_DUE_DATE", "block", "due date could not be read", "due_date")
    if issue_d and due_d:
        d_issue, d_due = date.fromisoformat(issue_d), date.fromisoformat(due_d)
        if d_due < d_issue:
            add("DUE_BEFORE_ISSUE", "block", f"due {due_d} is before issue {issue_d}", "due_date")
        elif (d_due - d_issue).days > MAX_PAYMENT_TERM_DAYS:
            add("UNUSUAL_PAYMENT_TERM", "review", f"{(d_due - d_issue).days} days between issue and due", "due_date")
        if today and d_issue > today:
            add("ISSUE_DATE_IN_FUTURE", "review", f"issue date {issue_d} is after today", "issue_date")

    # --- lines --------------------------------------------------------------------------
    lines = record.get("lines") or []
    if not lines:
        add("NO_LINES", "block", "no line items found", "lines")
    for i, line in enumerate(lines):
        label = f"line {i + 1} ({line.get('description') or '?'})"
        if line.get("amount") is None:
            add("LINE_AMOUNT_MISSING", "block", f"{label}: amount missing", f"lines[{i}].amount")
        if not line.get("description"):
            add("LINE_DESCRIPTION_MISSING", "block", f"{label}: description missing", f"lines[{i}].description")
        if not line.get("unit"):
            add("LINE_UNIT_MISSING", "block", f"{label}: unit missing (API requires it)", f"lines[{i}].unit")
        if line.get("tax_code") not in TAX_RATES:
            add("LINE_TAX_CODE_UNKNOWN", "block", f"{label}: tax rate not determinable", f"lines[{i}].tax_code")
        qty, price, amt = line.get("quantity"), line.get("unit_price"), line.get("amount")
        if qty is not None and price is not None and amt is not None and qty * price != amt:
            add("LINE_ARITHMETIC", "review", f"{label}: {qty} x {price} = {qty * price}, printed {amt}",
                f"lines[{i}].amount")
        if (qty is None) != (price is None):
            add("LINE_PARTIAL_QTY_PRICE", "review", f"{label}: only one of quantity / unit price was read",
                f"lines[{i}]")
        if amt is not None and amt < 0:
            add("NEGATIVE_LINE", "info", f"{label}: negative amount {amt} (discount)", f"lines[{i}].amount")

    computable = lines and all(l.get("amount") is not None and l.get("tax_code") in TAX_RATES for l in lines)

    # --- totals -------------------------------------------------------------------------
    subtotal, tax, total = record.get("subtotal"), record.get("tax_amount"), record.get("total_amount")
    header_total = record.get("header_total")
    for name, value in (("subtotal", subtotal), ("tax_amount", tax), ("total_amount", total)):
        if value is None:
            add("MISSING_TOTAL", "block", f"{name} could not be read", name)
    if computable:
        line_sum = sum(l["amount"] for l in lines)
        if subtotal is not None and line_sum != subtotal:
            add("SUBTOTAL_MISMATCH", "review", f"lines sum to {line_sum:,}, printed subtotal {subtotal:,}", "subtotal")
        by_code = expected_tax(lines)
        calc_tax = sum(by_code.values())
        if tax is not None and calc_tax != tax:
            add("TAX_MISMATCH", "review",
                f"tax recalculated per rate, rounded down = {calc_tax:,} {by_code}, printed {tax:,}", "tax_amount")
        for row in record.get("tax_breakdown") or []:
            code = row.get("tax_code")
            if code in by_code and row.get("tax_amount") is not None and row["tax_amount"] != by_code[code]:
                add("TAX_BREAKDOWN_MISMATCH", "review",
                    f"{code}: recalculated {by_code[code]:,}, printed {row['tax_amount']:,}", "tax_amount")
    if subtotal is not None and tax is not None and total is not None and subtotal + tax != total:
        add("TOTAL_MISMATCH", "review",
            f"subtotal {subtotal:,} + tax {tax:,} = {subtotal + tax:,}, but printed total is {total:,} "
            f"(difference {total - subtotal - tax:+,} JPY)", "total_amount")
    if header_total is not None and total is not None and header_total != total:
        add("HEADER_TOTAL_MISMATCH", "review",
            f"boxed 御請求金額 {header_total:,} differs from 合計 {total:,}", "total_amount")

    # --- handwriting --------------------------------------------------------------------
    for note in record.get("annotations") or []:
        if note.get("affects_field") not in ("none", "", None):
            add("HANDWRITTEN_CHANGE", "review",
                f"handwritten '{note['text']}' may change {note['affects_field']}"
                + (f" to {note['proposed_value']}" if note.get("proposed_value") else ""),
                note["affects_field"])
        else:
            add("HANDWRITTEN_NOTE", "info", f"handwritten/stamped '{note['text']}' (not used as data)")

    return issues, partner


def build_payload(record: dict, partner_code: str | None) -> dict:
    """Map the record onto the accounting API's POST /invoices body."""
    return {
        "partner_code": partner_code,
        "invoice_number": record.get("invoice_number"),
        "issue_date": record.get("issue_date"),
        "due_date": record.get("due_date"),
        "currency": "JPY",
        "lines": [
            {k: line.get(k) for k in ("description", "quantity", "unit", "unit_price", "amount", "tax_code")}
            for line in record.get("lines") or []
        ],
        "subtotal": record.get("subtotal"),
        "tax_amount": record.get("tax_amount"),
        "total_amount": record.get("total_amount"),
    }


def decide(issues: list[Issue]) -> str:
    if any(i.code.startswith("DUPLICATE") and i.severity == "block" for i in issues):
        return DUPLICATE
    if any(i.severity in ("block", "review") for i in issues):
        return NEEDS_REVIEW
    return AUTO_REGISTER
