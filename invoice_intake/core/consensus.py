"""Combine independent extractions from several models.

Money and identity fields are voted on as exact values. Line items are voted on as a whole
list of (quantity, unit_price, amount, tax_code) -- mixing lines from different models would
create a record no model actually read. Free text (descriptions, units) is taken from the
winning group and differences there are informational only.

Handwritten annotations are unioned: one model noticing a due-date change is enough to send
the invoice to a human (we prefer a false alarm to a silently missed change).
"""

from __future__ import annotations

from collections import Counter

from .normalize import comparable_text

VOTED_FIELDS = ["registration_no", "invoice_number", "issue_date", "due_date", "header_total",
                "subtotal", "tax_amount", "total_amount"]


def _line_key(lines: list[dict]) -> tuple:
    return tuple((l["quantity"], l["unit_price"], l["amount"], l["tax_code"]) for l in lines)


def _vote(values: list):
    counts = Counter(values)
    value, votes = counts.most_common(1)[0]
    tied = sum(1 for v in counts.values() if v == votes) > 1
    return value, votes, tied


def combine(extractions: list[dict]) -> dict:
    """extractions: [{"model": str, "normalized": dict}, ...] (successful ones only)."""
    if not extractions:
        raise ValueError("no successful extraction to combine")
    records = [e["normalized"] for e in extractions]
    models = [e["model"] for e in extractions]
    n = len(records)
    agreement: dict[str, dict] = {}

    winner_index = 0
    line_value, line_votes, line_tied = _vote([_line_key(r["lines"]) for r in records])
    winner_index = next(i for i, r in enumerate(records) if _line_key(r["lines"]) == line_value)
    merged = {k: v for k, v in records[winner_index].items()}
    agreement["lines"] = {
        "votes": line_votes, "of": n, "tied": line_tied,
        "dissent": [models[i] for i, r in enumerate(records) if _line_key(r["lines"]) != line_value],
    }

    for field in VOTED_FIELDS:
        value, votes, tied = _vote([r.get(field) for r in records])
        merged[field] = value
        agreement[field] = {
            "votes": votes, "of": n, "tied": tied,
            "dissent": {models[i]: r.get(field) for i, r in enumerate(records) if r.get(field) != value},
        }

    # Supplier name: compare loosely, keep the winning group's spelling.
    names = [comparable_text(r.get("supplier_name")) for r in records]
    name_value, name_votes, name_tied = _vote(names)
    merged["supplier_name"] = records[names.index(name_value)]["supplier_name"]
    agreement["supplier_name"] = {"votes": name_votes, "of": n, "tied": name_tied, "dissent": {}}

    desc_disagree = []
    for i, r in enumerate(records):
        if _line_key(r["lines"]) == line_value:
            for a, b in zip(r["lines"], merged["lines"]):
                if comparable_text(a["description"]) != comparable_text(b["description"]):
                    desc_disagree.append(f"{models[i]}: '{a['description']}' vs '{b['description']}'")

    # One entry per changed field: two readers often transcribe the same scribble slightly differently,
    # and the reviewer should see one card with both readings, not two cards. Plain notes/stamps
    # (affects_field "none") stay one per distinct text.
    by_key: dict = {}
    for model, r in zip(models, records):
        for note in r.get("annotations", []):
            field = note.get("affects_field") or "none"
            key = ("text", comparable_text(note["text"])) if field == "none" else ("field", field)
            if key not in by_key:
                by_key[key] = {**note, "reported_by": model}
            elif comparable_text(note["text"]) != comparable_text(by_key[key]["text"]):
                kept = by_key[key]
                kept["text"] = f"{kept['text']} / {note['text']}"
                kept["reported_by"] = f"{kept['reported_by']}, {model}"
                if not kept.get("proposed_value"):
                    kept["proposed_value"] = note.get("proposed_value")
    merged["annotations"] = list(by_key.values())
    merged["normalization_problems"] = sorted({p for r in records for p in r.get("normalization_problems", [])})
    return {"record": merged, "agreement": agreement, "models": models, "description_notes": desc_disagree}


def disagreements(agreement: dict) -> list[str]:
    """Fields where not every model returned the same value."""
    return [field for field, info in agreement.items() if info["votes"] < info["of"]]
