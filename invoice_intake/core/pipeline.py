"""One document in, one decision out.

Extraction cascade (cost-aware):
  1. Two models from different vendors read the document independently, in parallel.
  2. If they agree on every money/identity field and on the line items, done (2 calls).
  3. Otherwise a third model breaks the tie (3 calls). Fields still without a clear
     majority -- or, under the strict policy, any dissent at all -- go to a human.
Then the deterministic checks in validate.py run on the combined record, and the
duplicate guards run against what is already registered.
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import date

from . import consensus
from .document import Document, estimated_dpi
from .extract import ChatFn, extract_with_model
from .normalize import normalize_invoice_number
from .partners import match_partner
from .validate import Issue, build_payload, check_record, decide


def run_extractions(doc: Document, models: list[str] | tuple[str, ...], chat: ChatFn) -> list[dict]:
    """The cascade: the first two models read in parallel; later ones only run to break a disagreement."""
    first = list(models[:2])
    with ThreadPoolExecutor(max_workers=len(first)) as pool:
        results = list(pool.map(lambda m: extract_with_model(doc, m, chat), first))
    ok = [r for r in results if r["normalized"]]
    needs_tiebreak = len(ok) < 2 or consensus.disagreements(consensus.combine(ok)["agreement"])
    for extra in models[2:]:
        if not needs_tiebreak:
            break
        results.append(extract_with_model(doc, extra, chat))
        ok = [r for r in results if r["normalized"]]
        needs_tiebreak = len(ok) < 2
    return results


def duplicate_issues(record: dict, partner_code: str | None, sha256: str, registered: list[dict],
                     seen_hashes: set[str]) -> list[Issue]:
    issues = []
    if sha256 in seen_hashes:
        issues.append(Issue("DUPLICATE_FILE", "block", "this exact file was already processed"))
    number = normalize_invoice_number(record.get("invoice_number"))
    for reg in registered:
        same_partner = reg.get("partner_code") == partner_code
        if same_partner and normalize_invoice_number(reg.get("invoice_number")) == number:
            issues.append(Issue(
                "DUPLICATE_INVOICE", "block",
                f"{partner_code} {number} is already registered or in review ({reg.get('accounting_id', 'pending')}) - "
                "registering it again would pay it twice", "invoice_number"))
            break
        if (same_partner and reg.get("total_amount") == record.get("total_amount")
                and reg.get("issue_date") == record.get("issue_date")):
            issues.append(Issue(
                "POSSIBLE_DUPLICATE", "review",
                f"same supplier, issue date and total as {reg.get('invoice_number')} "
                f"({reg.get('accounting_id', 'pending')}) but a different number", "invoice_number"))
    return issues


def process(doc: Document, partners: list[dict], extractions: list[dict], registered: list[dict] | None = None,
            seen_hashes: set[str] | None = None, today: date | None = None, require_cross_check: bool = True,
            policy: str = "majority", min_scan_dpi: float = 90.0) -> dict:
    """Combine the model readings, run every check, and decide. Pure: no I/O.

    extractions: the output of run_extractions (or cached readings, in the benchmark).
    registered: invoices already in the accounting system (+ local ledger), for duplicate checks.
    policy: "majority" accepts a field when most models agree; "strict" sends any dissent to a person.
    min_scan_dpi: below this, scans go to a person even when the models agree."""
    ok = [e for e in extractions if e["normalized"]]
    base = {
        "filename": doc.filename, "sha256": doc.sha256, "source_kind": doc.source_kind,
        "page_count": len(doc.pages_jpeg),
        "extractions": [{k: e[k] for k in ("model", "raw", "usage", "error")} for e in extractions],
        "usage": summarize_usage(extractions),
    }
    if not ok:
        issue = Issue("EXTRACTION_FAILED", "block",
                      "no model returned a usable result: " + "; ".join(str(e["error"]) for e in extractions))
        return {**base, "decision": decide([issue]), "issues": [issue.to_dict()], "record": None,
                "payload": None, "partner": None, "agreement": {}}

    combined = consensus.combine(ok)
    record = combined["record"]
    partner_issues = vote_partner(ok, partners, record, combined["agreement"])
    issues, partner = check_record(record, partners, today)
    issues += partner_issues

    if require_cross_check and len(ok) < 2:
        issues.append(Issue("NOT_CROSS_CHECKED", "review",
                            "only one model produced a result, so nothing confirms it"))
    for field, info in combined["agreement"].items():
        if info["votes"] == info["of"] or field == "supplier_name":
            continue
        majority = info["votes"] * 2 > info["of"] and not info["tied"]
        if policy == "majority" and majority and info["votes"] >= 2:
            issues.append(Issue("MODEL_MAJORITY", "info",
                                f"{field}: {info['votes']}/{info['of']} models agree; dissent {info['dissent']}", field))
        else:
            issues.append(Issue("MODEL_DISAGREEMENT", "review",
                                f"{field}: models disagree ({info['votes']}/{info['of']}); dissent {info['dissent']}",
                                field))
    dpi = estimated_dpi(doc)
    if dpi is not None and dpi < min_scan_dpi:
        issues.append(Issue("LOW_RESOLUTION_SCAN", "review",
                            f"scan is about {dpi:.0f} dpi (minimum {min_scan_dpi:.0f}): small print may be misread even when "
                            "the AI models agree - compare the invoice number with the paper, or rescan at 200 dpi or more"))
    for note in combined["description_notes"]:
        issues.append(Issue("DESCRIPTION_VARIANT", "info", note))

    issues += duplicate_issues(record, partner.partner_code, doc.sha256, registered or [], seen_hashes or set())
    return {
        **base,
        "decision": decide(issues),
        "issues": [i.to_dict() for i in issues],
        "record": record,
        "payload": build_payload(record, partner.partner_code),
        "partner": {"partner_code": partner.partner_code, "method": partner.method,
                    "confident": partner.confident, "notes": partner.notes},
        "agreement": combined["agreement"],
    }


def vote_partner(ok: list[dict], partners: list[dict], record: dict, agreement: dict) -> list[Issue]:
    """Vote on *which partner* each model's reading resolves to, not on the raw 13-digit registration
    number (tiny print, the field models misread most on poor scans, and only used for identification).

    Confirmed when at least one model read a registration number that exactly equals the master's for
    the partner the others resolve to: a misread is very unlikely to land on exactly that number.
    Any model resolving to a *different* partner, or to conflicting evidence, goes to a human."""
    matches = [(e["model"], e["normalized"], match_partner(e["normalized"]["supplier_name"],
                                                           e["normalized"]["registration_no"], partners)) for e in ok]
    issues = []
    codes = {m.partner_code for _, _, m in matches if m.partner_code}
    conflicts = [model for model, _, m in matches if m.method == "conflict"]
    if conflicts:
        issues.append(Issue("PARTNER_CONFLICT", "review",
                            f"{', '.join(conflicts)}: registration no. and name point to different partners", "partner_code"))
    if len(codes) != 1:
        return issues  # none or several partners: check_record / the field vote flag it
    code = codes.pop()
    confirming = next((n for _, n, m in matches if m.partner_code == code and m.confident), None)
    if confirming:
        record["registration_no"] = confirming["registration_no"]
    reads = {model: n.get("registration_no") for model, n, _ in matches}
    agreement.pop("registration_no", None)
    agreement["partner_code"] = {
        "votes": sum(1 for _, _, m in matches if m.partner_code == code), "of": len(matches), "tied": False,
        "dissent": {model: m.partner_code for model, _, m in matches if m.partner_code != code},
        "registration_no_reads": reads,
    }
    return issues


def summarize_usage(extractions: list[dict]) -> dict:
    usages = [e["usage"] for e in extractions if e.get("usage")]
    known = [u["usd"] for u in usages if u.get("usd") is not None]
    return {
        "calls": len(extractions),
        "tokens_in": sum(u["tokens_in"] for u in usages),
        "tokens_out": sum(u["tokens_out"] for u in usages),
        "usd_known": round(sum(known), 6),
        "usd_complete": len(known) == len(usages),
        "max_latency_s": max((u["latency_s"] for u in usages), default=0),
    }
