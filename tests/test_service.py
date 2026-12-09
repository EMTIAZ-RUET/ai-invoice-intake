"""End-to-end service tests: ingest -> checks -> routing -> registration, against the real
accounting_api.py business logic (imported in-process, unchanged) and canned model outputs.
No network, no API key, no spend."""

import copy
import importlib.util
import json
from dataclasses import replace
from pathlib import Path

import pytest

from invoice_intake.adapters.store import Store
from invoice_intake.core import pipeline
from invoice_intake.core.extract import normalize_extraction
from invoice_intake.core.normalize import normalize_invoice_number
from invoice_intake.service import IntakeService
from invoice_intake.settings import Settings

ROOT = Path(__file__).resolve().parents[1]
GT = json.loads((ROOT / "benchmark" / "ground_truth.json").read_text())


def _load_api():
    spec = importlib.util.spec_from_file_location("accounting_api", ROOT / "accounting_api.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class InProcessAPI:
    """Same behaviour as the HTTP API (it *is* the API's code), without a server."""

    def __init__(self):
        self.mod = _load_api()
        self.mod._records = []

    def partners(self):
        return self.mod.PARTNERS

    def invoices(self):
        return list(self.mod._records)

    def register(self, payload):
        return self.mod._create_invoice(copy.deepcopy(payload))

    def reset(self):
        self.mod._records = []
        return {"removed": 0}


def raw_from_gt(name, **override):
    """What a model would return for this invoice if it read it perfectly."""
    gt = copy.deepcopy(GT[name])
    if not isinstance(gt["lines"], list):
        gt["lines"] = [{"description": f"治具部材 No.{i:03d}", "quantity": q, "unit": "個", "unit_price": 930 + 130 * (i - 1),
                        "amount": q * (930 + 130 * (i - 1)), "tax_code": "T10"} for i, q in zip(range(1, 27), range(6, 32))]
    names = {"P-1001": "株式会社山田製作所", "P-1002": "有限会社佐藤商店", "P-1003": "東京フーズ株式会社",
             "P-1004": "大阪機械工業株式会社", "P-1005": "みらいITソリューションズ株式会社"}
    by_rate = {}
    for line in gt["lines"]:
        rate = 10 if line["tax_code"] == "T10" else 8
        by_rate[rate] = by_rate.get(rate, 0) + line["amount"]
    raw = {
        "supplier_name": gt.get("supplier_name") or names[gt["partner_code"]],
        "registration_no": gt["registration_no"], "invoice_number": gt["invoice_number"],
        "invoice_number_footer": gt["invoice_number"], "issue_date": gt["issue_date"], "due_date": gt["due_date"],
        "header_total": gt["header_total"],
        "lines": [{**{k: l[k] for k in ("description", "quantity", "unit", "unit_price", "amount")},
                   "tax_rate_percent": 10 if l["tax_code"] == "T10" else 8} for l in gt["lines"]],
        "subtotal": gt["subtotal"],
        "tax_breakdown": [{"rate_percent": r, "taxable_amount": s, "tax_amount": int(s * r // 100)} for r, s in by_rate.items()],
        "total": gt["total_amount"], "handwritten_annotations": [], "page_count": 1,
    }
    raw.update(override)
    return raw


@pytest.fixture
def service(tmp_path, monkeypatch):
    calls = []

    def fake_extractions(doc, models, chat):
        calls.append(doc.filename)
        raw = FAKE_RAW[doc.filename]
        return [{"model": m, "raw": raw, "normalized": normalize_extraction(raw),
                 "usage": {"tokens_in": 1000, "tokens_out": 300, "latency_s": 1.0, "usd": 0.0005}, "error": None}
                for m in ("model-a", "model-b")]

    monkeypatch.setattr(pipeline, "run_extractions", fake_extractions)
    def no_network(*_args):
        raise AssertionError("tests must not call the real AI")

    svc = IntakeService(settings=Settings(data_dir=tmp_path), store=Store(tmp_path / "ledger.sqlite3"),
                        api=InProcessAPI(), chat=no_network)
    svc.calls = calls
    return svc


FAKE_RAW = {name: raw_from_gt(name) for name in GT if not name.startswith("_")}
FAKE_RAW["invoice_08.jpg"]["handwritten_annotations"] = [
    {"text": "→ 3/15 に変更", "affects_field": "due_date", "proposed_value": "3/15"}]


def ingest(service, name):
    return service.ingest(name, (ROOT / "invoices" / name).read_bytes())


def test_all_samples_route_as_expected(service):
    statuses = {name: ingest(service, name)["status"] for name in sorted(FAKE_RAW)}
    expected = {name: {"auto_register": "auto_registered", "duplicate": "duplicate", "needs_review": "needs_review"}
                [GT[name]["expected_decision"]] for name in FAKE_RAW}
    assert statuses == expected
    registered = {normalize_invoice_number(r["invoice_number"]) for r in service.api.invoices()}
    assert len(registered) == 8 and "YM-2026-0107" in registered


def test_same_file_twice_is_not_sent_to_the_ai_again(service):
    ingest(service, "invoice_01.pdf")
    second = ingest(service, "invoice_01.pdf")
    assert second["status"] == "duplicate"
    assert service.calls == ["invoice_01.pdf"]


def test_review_items_must_be_acknowledged(service):
    doc = ingest(service, "invoice_08.jpg")
    payload = {**doc["payload"], "due_date": "2026-03-15"}
    refused = service.approve(doc["id"], payload, "tanaka", acknowledged=[])
    assert refused.get("refused") and refused["status"] == "needs_review"
    # after the reviewer applies the handwritten change, only the handwriting flag remains and is acknowledged
    done = service.approve(doc["id"], payload, "tanaka", acknowledged=["HANDWRITTEN_CHANGE"])
    assert done["status"] == "registered", done.get("refused")
    assert any(r["due_date"] == "2026-03-15" for r in service.api.invoices())


def test_one_yen_rounding_cannot_be_forced_through(service):
    doc = ingest(service, "invoice_09.pdf")
    # Acknowledging the mismatch without fixing it: the accounting API itself refuses the numbers.
    result = service.approve(doc["id"], doc["payload"], "tanaka", acknowledged=["TOTAL_MISMATCH"])
    assert result["api"]["error"]["code"] == "AMOUNT_MISMATCH" and result["status"] == "needs_review"


def test_unknown_supplier_is_blocked(service):
    doc = ingest(service, "invoice_10.jpg")
    result = service.approve(doc["id"], doc["payload"], "tanaka", acknowledged=["PARTNER_NOT_MATCHED"])
    assert result.get("refused") and result["status"] == "needs_review"


def test_rescan_of_pending_invoice_is_a_duplicate_even_before_registration(service, monkeypatch):
    service.settings = replace(service.settings, auto_register=False)
    ingest(service, "invoice_01.pdf")  # waits for review, not registered yet
    assert ingest(service, "invoice_07.jpg")["status"] == "duplicate"


# ---------------------------------------------------------------- background queue (production behaviour)
def submit(service, name):
    return service.submit(name, (ROOT / "invoices" / name).read_bytes())


def test_upload_returns_at_once_and_workers_finish_the_job(service):
    doc = submit(service, "invoice_01.pdf")
    assert doc["status"] == "queued" and service.calls == []
    service.run_queue()
    assert service.store.get(doc["id"])["status"] == "auto_registered"


def test_same_file_twice_before_first_is_read_costs_one_ai_call(service):
    first, second = submit(service, "invoice_04.jpg"), submit(service, "invoice_04.jpg")
    service.run_queue()
    assert service.store.get(first["id"])["status"] == "auto_registered"
    assert service.store.get(second["id"])["status"] == "duplicate"
    assert service.calls == ["invoice_04.jpg"]
    copy = service.store.get(second["id"])["result"]
    assert copy["usage"]["usd_known"] == 0 and copy["processing_s"] is None  # no AI cost counted twice


def test_ai_failure_is_marked_failed_and_can_be_retried(service, monkeypatch):
    real = pipeline.run_extractions
    monkeypatch.setattr(pipeline, "run_extractions", lambda doc, models, chat: [
        {"model": m, "raw": None, "normalized": None, "usage": None, "error": "LLMError: 429"} for m in models[:2]])
    doc = service.ingest("invoice_05.jpg", (ROOT / "invoices" / "invoice_05.jpg").read_bytes())
    assert doc["status"] == "failed"
    monkeypatch.setattr(pipeline, "run_extractions", real)
    service.retry(doc["id"])
    service.run_queue()
    assert service.store.get(doc["id"])["status"] == "auto_registered"


def test_unfinished_work_is_resumed_after_a_restart(service):
    doc = submit(service, "invoice_06.jpg")          # queued, then the process "dies"
    restarted = IntakeService(store=service.store, api=service.api)
    restarted.start_workers(count=1)
    for _ in range(100):
        if service.store.get(doc["id"])["status"] not in ("queued", "processing"):
            break
        import time
        time.sleep(0.05)
    assert service.store.get(doc["id"])["status"] == "auto_registered"


def test_registered_invoice_cannot_be_approved_again(service):
    from invoice_intake.service import UploadError
    doc = ingest(service, "invoice_01.pdf")
    with pytest.raises(UploadError):
        service.approve(doc["id"], doc["payload"], "tanaka", [])
