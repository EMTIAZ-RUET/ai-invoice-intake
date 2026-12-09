"""Record what the Python code answers, so the Cloudflare (JavaScript) version can be tested against it.

    python scripts/make_parity_fixtures.py      # writes cloudflare/test/fixtures/parity.json

The JavaScript port in cloudflare/src/core must give exactly the same answers:
  - pipeline: every cached benchmark AI answer (all setups x all scan conditions x all 12 invoices,
    replayed in file order with the same duplicate history as the benchmark)
  - small functions: dates, amounts, tax codes, names, partner matching
  - checks on edited records (as a reviewer would change them)
  - the accounting system's answers to valid and invalid requests
No AI calls and no network: everything comes from benchmark/cache and the code itself.
"""

from __future__ import annotations

import copy
import importlib
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from benchmark import run_benchmark as rb  # noqa: E402
from invoice_intake.core import consensus, pipeline  # noqa: E402
from invoice_intake.core.document import estimated_dpi  # noqa: E402
from invoice_intake.core.extract import PROMPT, TEXT_LAYER_HINT, normalize_extraction  # noqa: E402
from invoice_intake.core.normalize import (  # noqa: E402
    NormalizationError,
    comparable_text,
    normalize_invoice_number,
    parse_date,
    tax_code_for_rate,
    to_int,
)
from invoice_intake.core.partners import match_partner, normalize_name  # noqa: E402
from invoice_intake.core.validate import build_payload, check_record, decide, expected_tax  # noqa: E402
from invoice_intake.settings import Settings  # noqa: E402

DEFAULTS = Settings()  # fixtures pin the shipped defaults, not whatever this machine's .env says

OUT = ROOT / "cloudflare" / "test" / "fixtures" / "parity.json"


def call(fn, *args):
    try:
        return {"ok": fn(*args)}
    except NormalizationError as exc:
        return {"error": str(exc)}


def page_sizes(doc):
    import io

    from PIL import Image
    return [list(Image.open(io.BytesIO(p)).size) for p in doc.pages_jpeg]


def pipeline_cases():
    rows = rb.load_cache()
    models = ["deepseek/deepseek-v4.1-flash", "zhipu/glm-5.3-flash", "minimax/minimax-m3"]
    import itertools
    systems = [([m], False) for m in models]
    systems += [(list(p), False) for p in itertools.combinations(models, 2)]
    systems += [(list(t), True) for t in itertools.permutations(models, 3)]
    raws, runs = {}, []
    for variant in rb.VARIANTS if hasattr(rb, "VARIANTS") else ("clean", "lowres", "skew"):
        docs = rb.documents(variant)
        meta = {f: {"filename": d.filename, "sha256": d.sha256, "source_kind": d.source_kind,
                    "page_sizes": page_sizes(d), "dpi": estimated_dpi(d)} for f, d in docs.items()}
        for ms, cascade in systems:
            registry, steps = [], []
            for fname in sorted(docs):
                exts = [rb._as_extraction(rows.get((variant, fname, m, 0)), m) for m in (ms[:2] if cascade else ms)]
                if cascade and len(ms) > 2:
                    ok = [e for e in exts if e["normalized"]]
                    if len(ok) < 2 or consensus.disagreements(consensus.combine(ok)["agreement"]):
                        exts.append(rb._as_extraction(rows.get((variant, fname, ms[2], 0)), ms[2]))
                for e in exts:
                    key = f"{variant}|{fname}|{e['model']}"
                    raws[key] = {"raw": e["raw"], "error": e["error"], "usage": e["usage"]}
                result = pipeline.process(docs[fname], rb.PARTNERS, exts, registered=copy.deepcopy(registry),
                                          require_cross_check=len(ms) > 1, policy=DEFAULTS.consensus_policy,
                                          min_scan_dpi=DEFAULTS.min_scan_dpi)
                steps.append({
                    "doc": meta[fname], "extractions": [f"{variant}|{fname}|{e['model']}" for e in exts],
                    "registered": copy.deepcopy(registry), "require_cross_check": len(ms) > 1,
                    "expect": {k: result[k] for k in ("decision", "issues", "record", "payload", "partner", "agreement",
                                                      "usage", "page_count", "source_kind")},
                })
                if result["decision"] != "duplicate" and result["payload"]:
                    registry.append(result["payload"])
            runs.append({"variant": variant, "models": ms, "cascade": cascade, "steps": steps})
    return raws, runs


def unit_cases():
    amounts = [None, 0, 1250, 1250.0, "1,250", "¥1,250", "△30,000", "▲500", "-1,000", "－２，０００", "(300)", "１２３",
               "12.00", "12.5", "abc", "", "null", "—", True, 3.5, "1 234", "￥98,000-"]
    dates = ["2026年1月7日", "2026/01/18", "2026-1-5", "令和8年2月5日", "令和元年5月1日", "R8.2.5", "H31/4/30",
             "平成31年4月30日", "昭和64年1月7日", "２０２６年３月１５日", "2026年2月30日", "1/15", "", None, "2026.3.1",
             "2026 年 3 月 1 日"]
    rates = [10, 8, "10%", "8%", 0.1, 0.08, "１０％", 5, None, "abc", 10.0, "8.0", 8.5, 9.5, 10.5, 7.5, "0.085", ""]
    texts = ["  冷凍食材 セット ", "ＡＢＣ（株）", "保冷配送料", "Item [A]・B", None, "MIT-2026-014", " ab\tC "]
    names = ["株式会社山田製作所", "ヤマダ製作所", "(株)山田製作所", "㈱ 山田 製作所", "みらいＩＴソリューションズ株式会社",
             "新星ロジスティクス株式会社", "大阪機械工業", "東京フーズ", None, ""]
    partner_inputs = [
        ("株式会社山田製作所", "T1010001000101"), ("ヤマダ製作所", "T1010001000101"), ("山田製作所", None),
        ("株式会社山田製作所", "T2020002000202"), ("謎の会社", "T1010001000101"), ("東京フーズ株式会社", "T3030003000309"),
        ("新星ロジスティクス株式会社", "T6060006000606"), ("大阪機械工業株式会社", "T 4040 0040 00404"),
        ("みらいITソリューション株式会社", None), ("佐藤商店", "t2020002000202"), (None, None), ("山田製作", None),
    ]
    gt = rb.GT
    partners = rb.PARTNERS
    out = {
        "to_int": [{"in": v, **call(to_int, v)} for v in amounts],
        "parse_date": [{"in": v, **call(parse_date, v)} for v in dates],
        "tax_code_for_rate": [{"in": v, "ok": tax_code_for_rate(v)} for v in rates],
        "comparable_text": [{"in": v, "ok": comparable_text(v)} for v in texts],
        "normalize_invoice_number": [{"in": v, "ok": normalize_invoice_number(v)} for v in texts],
        "normalize_name": [{"in": v, "ok": normalize_name(v)} for v in names],
        "match_partner": [{"in": [n, r], "ok": vars(match_partner(n, r, partners))} for n, r in partner_inputs],
        "normalize_extraction": [],
        "check_record": [],
    }
    # Odd raw outputs (strings, wareki, negatives, junk) through normalize_extraction.
    odd = [
        {"supplier_name": " 株式会社 山田製作所 ", "registration_no": "T1010001000101", "invoice_number": "ym-2026 0107",
         "invoice_number_footer": "YM-2026-0107", "issue_date": "令和8年1月7日", "due_date": "2026/02/28",
         "header_total": "334,400", "lines": [{"description": "部品", "quantity": "120", "unit": "個", "unit_price": "1,250",
                                                "tax_rate_percent": "10%", "amount": "150,000"},
                                               {"description": "値引", "quantity": None, "unit": "式", "unit_price": None,
                                                "tax_rate_percent": None, "amount": "△10,000"}],
         "subtotal": "140,000", "tax_breakdown": [{"rate_percent": 10, "taxable_amount": "140,000", "tax_amount": "14,000"}],
         "total": 154000,
         "handwritten_annotations": [{"text": "受領 1/20", "affects_field": "None", "proposed_value": None}, "junk",
                                     {"text": "→3/15", "affects_field": "DUE_DATE", "proposed_value": "3/15"}]},
        {"supplier_name": None, "invoice_number": None, "issue_date": "1/15", "due_date": None, "lines": None,
         "tax_breakdown": [{"rate_percent": 8, "tax_amount": None}, {"rate_percent": 10, "tax_amount": "x"}], "total": "12.5"},
        {},
    ]
    out["normalize_extraction"] = [{"in": r, "ok": normalize_extraction(r)} for r in odd]
    # check_record on ground-truth records and on edits a reviewer could make.
    from datetime import date
    today = date(2026, 3, 1)
    for fname in sorted(gt):
        base = rb_gt_record(fname)
        variants = [("as_printed", base)]
        r = copy.deepcopy(base)
        r["lines"][0]["amount"] += 1
        variants.append(("line_off_by_one", r))
        r = copy.deepcopy(base)
        r["due_date"], r["issue_date"] = r["issue_date"], r["due_date"]
        variants.append(("dates_swapped", r))
        r = copy.deepcopy(base)
        r["issue_date"] = "2026-12-31"
        r["due_date"] = "2027-09-30"
        variants.append(("future_long_term", r))
        r = copy.deepcopy(base)
        r["lines"][0]["unit"] = None
        r["lines"][0]["tax_code"] = None
        r["lines"][0]["quantity"] = None
        variants.append(("missing_bits", r))
        r = copy.deepcopy(base)
        r["header_total"] = (r["header_total"] or 0) + 100
        r["invoice_number_footer"] = "OTHER-1"
        r["annotations"] = [{"text": "→3/15", "affects_field": "due_date", "proposed_value": "3/15"},
                            {"text": "受領", "affects_field": "none", "proposed_value": None}]
        r["normalization_problems"] = ["total: amount has decimals: '12.5'"]
        variants.append(("header_footer_handwriting", r))
        r = copy.deepcopy(base)
        r["tax_amount"] = (r["tax_amount"] or 0) + 1
        r["total_amount"] = (r["total_amount"] or 0) - 2
        r["tax_breakdown"] = [{"tax_code": "T10", "tax_amount": 1}]
        r["lines"][0]["amount"] = -abs(r["lines"][0]["amount"])
        variants.append(("tax_and_total_wrong", r))
        r = copy.deepcopy(base)
        r["lines"] = []
        r["invoice_number"] = None
        variants.append(("empty", r))
        r = copy.deepcopy(base)
        r["supplier_name"], r["registration_no"] = "山田製作", None
        r["tax_amount"] = None
        variants.append(("fuzzy_supplier", r))
        for name, record in variants:
            issues, partner = check_record(record, partners, today)
            out["check_record"].append({
                "name": f"{fname}:{name}", "record": record,
                "ok": {"issues": [i.to_dict() for i in issues], "partner": vars(partner),
                       "decision": decide(issues), "payload": build_payload(record, partner.partner_code),
                       "expected_tax": expected_tax(record["lines"]) if all(
                           ln.get("tax_code") in ("T10", "T08") and ln.get("amount") is not None for ln in record["lines"])
                       else None},
            })
    return out


def rb_gt_record(fname):
    """The ground truth as a normalised record (same helper the Python tests use)."""
    sys.path.insert(0, str(ROOT / "tests"))
    test_mod = importlib.import_module("test_deterministic")
    return copy.deepcopy(test_mod.gt_record(fname))


def accounting_cases():
    api = importlib.import_module("accounting_api")
    api._records = []
    good = [build_payload(rb_gt_record(f), rb.GT[f]["partner_code"]) for f in sorted(rb.GT)
            if rb.GT[f]["expected_decision"] == "auto_register"]
    requests = []
    for p in good:
        requests.append(p)
    requests.append(good[0])  # duplicate
    bad = copy.deepcopy(good[1])
    bad["invoice_number"] = "NEW-1"
    for mutate in [
        lambda p: p.update(partner_code="P-9999"),
        lambda p: p["lines"][0].update(tax_code="T05"),
        lambda p: p.update(due_date="2020-01-01"),
        lambda p: p.update(subtotal=p["subtotal"] + 1),
        lambda p: p.update(tax_amount=p["tax_amount"] + 1),
        lambda p: p.update(total_amount=p["total_amount"] + 1),
        lambda p: p.update(issue_date="2026/01/01"),
        lambda p: p.update(issue_date="2026-02-30"),
        lambda p: p.update(currency="USD"),
        lambda p: p.update(subtotal=None),
        lambda p: p.update(lines=[]),
        lambda p: p["lines"][0].update(unit=""),
        lambda p: p["lines"][0].update(quantity="3"),
        lambda p: p.update(invoice_number=""),
        lambda p: p["lines"][0].pop("tax_code"),
    ]:
        p = copy.deepcopy(bad)
        mutate(p)
        requests.append(p)
    requests.append("not an object")
    out = []
    for p in requests:
        status, body = api._create_invoice(copy.deepcopy(p))
        out.append({"in": p, "status": status, "body": body})
    return {"partners": api.PARTNERS, "requests": out}


def main():
    raws, runs = pipeline_cases()
    fixtures = {
        "prompt": PROMPT, "text_layer_hint": TEXT_LAYER_HINT,
        "partners": rb.PARTNERS, "min_scan_dpi": DEFAULTS.min_scan_dpi, "policy": DEFAULTS.consensus_policy,
        "raws": raws, "runs": runs, "units": unit_cases(), "accounting": accounting_cases(),
    }
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(fixtures, ensure_ascii=False))
    steps = sum(len(r["steps"]) for r in runs)
    print(f"wrote {OUT.relative_to(ROOT)}: {len(runs)} runs, {steps} pipeline cases, "
          f"{sum(len(v) for v in fixtures['units'].values())} unit cases, {len(fixtures['accounting']['requests'])} API cases")


if __name__ == "__main__":
    main()
