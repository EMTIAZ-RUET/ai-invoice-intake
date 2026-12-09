"""Tests for everything that does not involve an LLM: normalisation, partner matching,
validation rules and the duplicate guard. These are the parts we rely on to catch the
model's mistakes, so they must themselves be right."""

import copy
import json
from pathlib import Path

import pytest

from invoice_intake.core.consensus import combine
from invoice_intake.core.normalize import NormalizationError, parse_date, tax_code_for_rate, to_int
from invoice_intake.core.partners import match_partner
from invoice_intake.core.pipeline import duplicate_issues
from invoice_intake.core.validate import build_payload, check_record, decide, expected_tax

ROOT = Path(__file__).resolve().parents[1]
GT = json.loads((ROOT / "benchmark" / "ground_truth.json").read_text())
PARTNERS = [
    {"partner_code": "P-1001", "name": "株式会社山田製作所", "aliases": ["ヤマダ製作所", "山田製作所"], "registration_no": "T1010001000101"},
    {"partner_code": "P-1002", "name": "有限会社佐藤商店", "aliases": ["佐藤商店"], "registration_no": "T2020002000202"},
    {"partner_code": "P-1003", "name": "東京フーズ株式会社", "aliases": ["東京フーズ"], "registration_no": "T3030003000303"},
    {"partner_code": "P-1004", "name": "大阪機械工業株式会社", "aliases": ["大阪機械", "大阪機械工業"], "registration_no": "T4040004000404"},
    {"partner_code": "P-1005", "name": "みらいITソリューションズ株式会社", "aliases": ["みらいIT"], "registration_no": "T5050005000505"},
]


@pytest.mark.parametrize("raw,expected", [
    ("2026年1月7日", "2026-01-07"), ("2026/01/18", "2026-01-18"), ("令和8年2月5日", "2026-02-05"),
    ("令和元年5月1日", "2019-05-01"), ("２０２６年２月２８日", "2026-02-28"), ("2026-03-31", "2026-03-31"),
])
def test_parse_date(raw, expected):
    assert parse_date(raw) == expected


@pytest.mark.parametrize("raw", ["2026年2月30日", "next month", "", None])
def test_parse_date_rejects(raw):
    with pytest.raises(NormalizationError):
        parse_date(raw)


@pytest.mark.parametrize("raw,expected", [
    ("△30,000", -30000), ("▲ 30,000", -30000), ("¥1,250", 1250), (1250, 1250), (1250.0, 1250),
    ("１２，０００", 12000), (None, None), ("-500", -500),
])
def test_to_int(raw, expected):
    assert to_int(raw) == expected


def test_to_int_rejects_decimals():
    with pytest.raises(NormalizationError):
        to_int("12.5")


def test_tax_codes():
    assert tax_code_for_rate(10) == "T10" and tax_code_for_rate("8%") == "T08" and tax_code_for_rate(0.1) == "T10"
    assert tax_code_for_rate(5) is None


def test_partner_alias_and_registration_number():
    m = match_partner("ヤマダ製作所", "T1010001000101", PARTNERS)
    assert m.partner_code == "P-1001" and m.confident


def test_partner_unknown_supplier_is_not_guessed():
    m = match_partner("新星ロジスティクス株式会社", "T9090009000909", PARTNERS)
    assert m.partner_code is None


def test_partner_conflict_goes_to_human():
    m = match_partner("東京フーズ株式会社", "T1010001000101", PARTNERS)
    assert m.partner_code is None and m.method == "conflict"


def test_tax_is_per_code_and_rounded_down():
    lines = [{"amount": 67200, "tax_code": "T08"}, {"amount": 36000, "tax_code": "T10"},
             {"amount": 8640, "tax_code": "T08"}, {"amount": 3500, "tax_code": "T10"}]
    assert expected_tax(lines) == {"T08": 6067, "T10": 3950}


def gt_record(name):
    """Ground-truth invoice shaped like a normalised extraction."""
    gt = copy.deepcopy(GT[name])
    lines = gt["lines"] if isinstance(gt["lines"], list) else jig26()
    by_code = expected_tax(lines)
    return {
        "supplier_name": gt.get("supplier_name") or next((p["name"] for p in PARTNERS if p["partner_code"] == gt["partner_code"]), ""),
        "registration_no": gt["registration_no"], "invoice_number": gt["invoice_number"],
        "invoice_number_footer": gt["invoice_number"], "issue_date": gt["issue_date"], "due_date": gt["due_date"],
        "header_total": gt["header_total"], "lines": lines, "subtotal": gt["subtotal"],
        "tax_breakdown": [{"tax_code": c, "tax_amount": v} for c, v in by_code.items()],
        "tax_amount": gt["tax_amount"], "total_amount": gt["total_amount"], "annotations": [],
        "normalization_problems": [],
    }


def jig26():
    return [{"description": f"治具部材 No.{i:03d}", "quantity": q, "unit": "個", "unit_price": 930 + 130 * (i - 1),
             "amount": q * (930 + 130 * (i - 1)), "tax_code": "T10"} for i, q in zip(range(1, 27), range(6, 32))]


@pytest.mark.parametrize("name", [n for n in GT if not n.startswith("_")])
def test_ground_truth_is_internally_consistent(name):
    """Guards against typos in the hand-made labels (except 09, whose printed total really is off by 1)."""
    rec = gt_record(name)
    assert sum(l["amount"] for l in rec["lines"]) == rec["subtotal"]
    assert sum(expected_tax(rec["lines"]).values()) == rec["tax_amount"]
    if name != "invoice_09.pdf":
        assert rec["subtotal"] + rec["tax_amount"] == rec["total_amount"] == rec["header_total"]


def test_clean_invoice_auto_registers():
    issues, partner = check_record(gt_record("invoice_01.pdf"), PARTNERS)
    assert decide(issues) == "auto_register", [i.message for i in issues]
    assert build_payload(gt_record("invoice_01.pdf"), partner.partner_code)["partner_code"] == "P-1001"


def test_one_yen_total_error_is_caught():
    issues, _ = check_record(gt_record("invoice_09.pdf"), PARTNERS)
    assert "TOTAL_MISMATCH" in {i.code for i in issues} and decide(issues) == "needs_review"


def test_misread_digit_is_caught():
    rec = gt_record("invoice_04.jpg")
    rec["lines"][1]["amount"] = 141000  # 147,000 misread as 141,000
    issues, _ = check_record(rec, PARTNERS)
    assert {"LINE_ARITHMETIC", "SUBTOTAL_MISMATCH"} <= {i.code for i in issues}


def test_unknown_partner_blocks():
    issues, _ = check_record(gt_record("invoice_10.jpg"), PARTNERS)
    assert "PARTNER_NOT_MATCHED" in {i.code for i in issues} and decide(issues) == "needs_review"


def test_handwritten_due_date_change_goes_to_review():
    rec = gt_record("invoice_08.jpg")
    rec["annotations"] = [{"text": "→3/15に変更", "affects_field": "due_date", "proposed_value": "3/15"}]
    issues, _ = check_record(rec, PARTNERS)
    assert decide(issues) == "needs_review"


def test_receipt_stamp_does_not_block():
    rec = gt_record("invoice_04.jpg")
    rec["annotations"] = [{"text": "受領 1/20 経理", "affects_field": "none", "proposed_value": None}]
    issues, _ = check_record(rec, PARTNERS)
    assert decide(issues) == "auto_register"


def test_duplicate_of_registered_invoice_is_blocked():
    rec = gt_record("invoice_07.jpg")
    registered = [{"partner_code": "P-1001", "invoice_number": "YM-2026-0107", "accounting_id": "ACC-0001"}]
    issues = duplicate_issues(rec, "P-1001", "abc", registered, set())
    assert decide(issues) == "duplicate"


def test_consensus_flags_disagreement_and_unions_handwriting():
    a, b = gt_record("invoice_08.jpg"), gt_record("invoice_08.jpg")
    b["due_date"] = "2026-03-15"
    b["annotations"] = [{"text": "3/15に変更", "affects_field": "due_date", "proposed_value": "3/15"}]
    combined = combine([{"model": "m1", "normalized": a}, {"model": "m2", "normalized": b}])
    assert combined["agreement"]["due_date"]["tied"]
    assert len(combined["record"]["annotations"]) == 1


def test_same_scribble_read_two_ways_is_one_review_item():
    a, b = gt_record("invoice_08.jpg"), gt_record("invoice_08.jpg")
    a["annotations"] = [{"text": "→3/15に変更", "affects_field": "due_date", "proposed_value": "2026-03-15"},
                        {"text": "至急", "affects_field": "none", "proposed_value": None}]
    b["annotations"] = [{"text": "→ 3/15 に変更", "affects_field": "due_date", "proposed_value": None},
                        {"text": "至急", "affects_field": "none", "proposed_value": None}]
    notes = combine([{"model": "m1", "normalized": a}, {"model": "m2", "normalized": b}])["record"]["annotations"]
    assert len(notes) == 2
    change = next(n for n in notes if n["affects_field"] == "due_date")
    assert change["proposed_value"] == "2026-03-15"


def test_low_resolution_scan_is_never_auto_registered():
    import io

    from PIL import Image

    from invoice_intake.core.document import Document, estimated_dpi

    def page(width, height):
        buf = io.BytesIO()
        Image.new("RGB", (width, height), "white").save(buf, format="JPEG")
        return buf.getvalue()

    copier = Document("a.jpg", "x", [page(1275, 1780)], None, "image")
    fax = Document("b.jpg", "y", [page(574, 801)], None, "image")
    vector = Document("c.pdf", "z", [page(574, 801)], "text", "pdf_text")
    assert estimated_dpi(copier) > 150 and estimated_dpi(fax) < 120 and estimated_dpi(vector) is None
