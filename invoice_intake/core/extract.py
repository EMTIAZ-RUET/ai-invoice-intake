"""LLM extraction: prompt, response parsing, and conversion of the raw transcription into
a normalised record. The model transcribes; code interprets.

The AI client is passed in (`chat`), so this module never does network I/O itself: the app passes
the real gateway client, the benchmark passes a cached one, and tests pass a fake."""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from typing import Any, Protocol

from .document import Document
from .normalize import NormalizationError, clean_text, normalize_invoice_number, parse_date, tax_code_for_rate, to_int


class ChatResponse(Protocol):
    content: str
    usage: dict


ChatFn = Callable[[str, list[dict]], ChatResponse]
"""chat(model, messages) -> response with .content (the model's text) and .usage (tokens, latency, cost)."""

PROMPT = """You are transcribing a Japanese supplier invoice (請求書 / 御請求書) for accounts-payable data entry.

Transcribe exactly what is PRINTED. Do not calculate, correct or fill in anything that is not printed.
If a printed number looks arithmetically wrong, still report the printed number: separate code checks the arithmetic.

Rules
- Supplier = the ISSUER (the company block with 登録番号 / TEL / address), never the addressee marked 御中.
- registration_no: the 登録番号 exactly as printed (T followed by 13 digits).
- invoice_number: the 請求書番号 at the top. invoice_number_footer: the number printed at the bottom of the page, or null.
- Dates: copy them as printed, e.g. "2026年1月7日", "2026/01/18", "令和8年2月5日". Do not convert.
- header_total: the 御請求金額（税込） amount near the top.
- Amounts: plain integers, no commas or ¥. An amount printed with △ or ▲ or a minus sign in front is NEGATIVE.
- lines: one entry per row of the item table, from every page, in order. quantity and unit_price are null when the
  cell is blank (typical for lump-sum 式 rows). unit is the 単位 text. tax_rate_percent comes from a 税率 column if
  the table has one, otherwise null.
- tax_breakdown: one entry per 消費税 row: the rate, the taxable base in （対象 ...）, and the tax amount.
- handwritten_annotations: list EVERY handwritten or stamped mark (pen, coloured ink, stamps). Handwriting must NOT
  change any printed field above; report it here instead. affects_field = the field the note tries to change
  ("due_date", "issue_date", "amount", "bank_account", "partner", "other") or "none" for receipt stamps, memos and
  priority marks. proposed_value = the new value it proposes, as written, or null.

Return ONLY a JSON object, no prose, no code fences:
{
  "supplier_name": str, "registration_no": str|null,
  "invoice_number": str, "invoice_number_footer": str|null,
  "issue_date": str, "due_date": str,
  "header_total": int|null,
  "lines": [{"description": str, "quantity": int|null, "unit": str|null, "unit_price": int|null,
             "tax_rate_percent": int|null, "amount": int}],
  "subtotal": int|null,
  "tax_breakdown": [{"rate_percent": int, "taxable_amount": int|null, "tax_amount": int}],
  "total": int|null,
  "handwritten_annotations": [{"text": str, "affects_field": str, "proposed_value": str|null}],
  "page_count": int
}"""

TEXT_LAYER_HINT = """
This PDF also has an embedded text layer, extracted below. Use it to confirm characters and digits, and the image
for the table layout and anything handwritten. The text layer can be incomplete (characters dropped by the PDF
font): if something is visible in the image but missing from the text layer, use what the image shows.
<text_layer>
{text}
</text_layer>"""


def build_messages(doc: Document) -> list[dict]:
    text = PROMPT
    if doc.text_layer:
        text += TEXT_LAYER_HINT.format(text=doc.text_layer[:20000])
    content: list[dict] = [{"type": "text", "text": text}]
    for page in doc.pages_b64:
        content.append({"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{page}"}})
    return [{"role": "user", "content": content}]


def parse_json(text: str) -> dict:
    """Tolerant JSON parsing: strips code fences / prose, tolerates control characters."""
    cleaned = re.sub(r"^```(?:json)?|```$", "", text.strip(), flags=re.MULTILINE).strip()
    start, end = cleaned.find("{"), cleaned.rfind("}")
    if start < 0 or end < 0:
        raise ValueError("no JSON object in model output")
    return json.loads(cleaned[start:end + 1], strict=False)


def extract_with_model(doc: Document, model: str, chat: ChatFn) -> dict:
    """One model, one document. Returns {"model", "raw", "normalized", "usage", "error"}."""
    result: dict[str, Any] = {"model": model, "raw": None, "normalized": None, "usage": None, "error": None}
    try:
        response = chat(model, build_messages(doc))
        result["usage"] = response.usage
        result["raw"] = parse_json(response.content)
        result["normalized"] = normalize_extraction(result["raw"])
    except Exception as exc:  # noqa: BLE001 - every failure becomes a reviewable error, never a crash
        result["error"] = f"{type(exc).__name__}: {exc}"[:500]
    return result


def normalize_extraction(raw: dict) -> dict:
    """Raw transcription -> typed record. Problems are collected, not raised."""
    problems: list[str] = []

    def amount(value, label):
        try:
            return to_int(value)
        except NormalizationError as exc:
            problems.append(f"{label}: {exc}")
            return None

    def iso(value, label):
        try:
            return parse_date(value)
        except NormalizationError as exc:
            problems.append(f"{label}: {exc}")
            return None

    breakdown = []
    for i, row in enumerate(raw.get("tax_breakdown") or []):
        breakdown.append({
            "tax_code": tax_code_for_rate(row.get("rate_percent")),
            "rate_percent": row.get("rate_percent"),
            "taxable_amount": amount(row.get("taxable_amount"), f"tax_breakdown[{i}].taxable_amount"),
            "tax_amount": amount(row.get("tax_amount"), f"tax_breakdown[{i}].tax_amount"),
        })
    single_code = breakdown[0]["tax_code"] if len(breakdown) == 1 else None

    lines = []
    for i, row in enumerate(raw.get("lines") or []):
        code = tax_code_for_rate(row.get("tax_rate_percent")) or single_code
        lines.append({
            "description": clean_text(row.get("description")),
            "quantity": amount(row.get("quantity"), f"lines[{i}].quantity"),
            "unit": clean_text(row.get("unit")) or None,
            "unit_price": amount(row.get("unit_price"), f"lines[{i}].unit_price"),
            "amount": amount(row.get("amount"), f"lines[{i}].amount"),
            "tax_code": code,
        })

    printed_tax = None
    if breakdown and all(b["tax_amount"] is not None for b in breakdown):
        printed_tax = sum(b["tax_amount"] for b in breakdown)

    annotations = []
    for note in raw.get("handwritten_annotations") or []:
        if not isinstance(note, dict):
            continue
        annotations.append({
            "text": clean_text(note.get("text")),
            "affects_field": clean_text(note.get("affects_field") or "none").lower(),
            "proposed_value": note.get("proposed_value"),
        })

    footer = raw.get("invoice_number_footer")
    return {
        "supplier_name": clean_text(raw.get("supplier_name")),
        "registration_no": clean_text(raw.get("registration_no")) or None,
        "invoice_number": normalize_invoice_number(raw.get("invoice_number")) or None,
        "invoice_number_footer": normalize_invoice_number(footer) if footer else None,
        "issue_date": iso(raw.get("issue_date"), "issue_date"),
        "due_date": iso(raw.get("due_date"), "due_date"),
        "header_total": amount(raw.get("header_total"), "header_total"),
        "lines": lines,
        "subtotal": amount(raw.get("subtotal"), "subtotal"),
        "tax_breakdown": breakdown,
        "tax_amount": printed_tax,
        "total_amount": amount(raw.get("total"), "total"),
        "annotations": annotations,
        "normalization_problems": problems,
    }
