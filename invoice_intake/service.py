"""Application service: ties the pipeline, the ledger and the accounting API together.
Used by both the CLI and the web UI, so the rules are the same in both.

Flow:  submit() stores the file as 'queued' and returns at once
       -> a background worker calls process(): AI reading (slow, in parallel)
       -> then, one document at a time under a lock: duplicate checks + decision + registration.
The lock matters: two copies of the same invoice processed at the same moment must not both
pass the duplicate check before either is registered."""

from __future__ import annotations

import hashlib
import queue
import threading
import time
from datetime import date
from pathlib import Path

from . import logs
from .adapters.accounting import AccountingClient
from .adapters.ingest import SUPPORTED, load_bytes
from .adapters.llm import GatewayClient
from .adapters.store import IN_PROGRESS, Store
from .core import pipeline
from .core.extract import ChatFn
from .core.validate import Issue, build_payload, check_record, decide
from .settings import Settings, get_settings

MAX_UPLOAD_BYTES = 15 * 1024 * 1024
log = logs.get("service")


class UploadError(ValueError):
    pass


class IntakeService:
    """The use cases: submit a file, read it, decide, register; and the human actions on top.

    Every dependency can be passed in (tests pass fakes); by default each one is built from Settings."""

    def __init__(self, settings: Settings | None = None, store: Store | None = None,
                 api: AccountingClient | None = None, chat: ChatFn | None = None):
        self.settings = settings or get_settings()
        self.store = store or Store(self.settings.data_dir / "ledger.sqlite3")
        self.api = api or AccountingClient(self.settings.accounting_api_url, self.settings.accounting_api_key)
        self.chat: ChatFn = chat or GatewayClient(self.settings)
        self._partners: list[dict] | None = None
        self._decide_lock = threading.Lock()
        self._queue: queue.Queue[str] = queue.Queue()
        self._threads: list[threading.Thread] = []
        self._busy = 0

    @property
    def partners(self) -> list[dict]:
        if self._partners is None:
            self._partners = self.api.partners()
        return self._partners

    def _known_invoices(self, exclude_id: str | None = None) -> list[dict]:
        try:
            remote = self.api.invoices()
        except Exception:  # noqa: BLE001 - API down: the local ledger still protects us
            remote = []
        return remote + self.store.active_payloads(exclude_id)

    # ------------------------------------------------------------------ intake
    def submit(self, filename: str, data: bytes) -> dict:
        """Store the file and queue it. Returns immediately; a worker does the AI reading."""
        doc_id = self._create(filename, data)
        self._queue.put(doc_id)
        log_doc(doc_id, filename, "queued")
        return self.store.get(doc_id)

    def ingest(self, filename: str, data: bytes) -> dict:
        """Synchronous version (CLI and tests): store, read, decide, register, return the result."""
        doc_id = self._create(filename, data)
        return self.process(doc_id)

    def _create(self, filename: str, data: bytes) -> str:
        if Path(filename).suffix.lower() not in SUPPORTED:
            raise UploadError(f"{filename}: this file type is not supported (use PDF, JPG, PNG, TIFF or WEBP)")
        if not data:
            raise UploadError(f"{filename}: the file is empty")
        if len(data) > MAX_UPLOAD_BYTES:
            raise UploadError(f"{filename}: the file is larger than 15 MB")
        return self.store.create(filename, hashlib.sha256(data).hexdigest(), data)

    def process(self, doc_id: str) -> dict:
        """Read one stored document with AI, check it, decide, and register it if safe."""
        started = time.monotonic()
        doc_row = self.store.get(doc_id)
        try:
            earlier = self.store.earlier_same_file(doc_id, doc_row["sha256"])
            if earlier:
                # Same bytes as an earlier upload: no AI call (saves cost), never registered twice.
                issue = Issue("DUPLICATE_FILE", "block", f"identical file already received as {earlier['filename']} "
                                                         f"(status {earlier['status']})")
                self.store.update(doc_id, "same file received before - not sent to AI", status="duplicate",
                                  # no AI call was made: don't inherit the earlier cost or timing (would double-count stats)
                                  result={**(earlier["result"] or {}), "decision": "duplicate",
                                          "usage": pipeline.summarize_usage([]), "processing_s": None},
                                  payload=earlier["payload"], issues=[issue.to_dict()])
                return self.store.get(doc_id)

            self.store.update(doc_id, "AI reading started", status="processing")
            doc = load_bytes(doc_row["filename"], self.store.file_path(doc_id).read_bytes())  # keep the real name
            # the slow part (AI reading) runs outside the lock, so several invoices are read at once
            extractions = pipeline.run_extractions(doc, self.settings.models, self.chat)

            with self._decide_lock:
                result = pipeline.process(doc, self.partners, extractions, registered=self._known_invoices(doc_id),
                                          today=date.today(), policy=self.settings.consensus_policy,
                                          min_scan_dpi=self.settings.min_scan_dpi)
                result["processing_s"] = round(time.monotonic() - started, 1)
                if result["record"] is None:
                    self.store.update(doc_id, "AI could not read the file", status="failed", result=result,
                                      issues=result["issues"])
                    log_doc(doc_id, doc_row["filename"], "failed", reason="extraction")
                    return self.store.get(doc_id)
                status = "duplicate" if result["decision"] == "duplicate" else "needs_review"
                self.store.update(doc_id, f"AI reading done: {result['decision']}", status=status, result=result,
                                  payload=result["payload"], issues=result["issues"])
                log_doc(doc_id, doc_row["filename"], result["decision"], seconds=result["processing_s"],
                        usd=result["usage"]["usd_known"], calls=result["usage"]["calls"])
                if result["decision"] == "auto_register" and self.settings.auto_register:
                    return self._register(doc_id, result["payload"], actor="auto")
            return self.store.get(doc_id)
        except Exception as exc:  # noqa: BLE001 - one bad file must never stop the queue
            log.exception("processing failed", extra={"fields": {"doc_id": doc_id}})
            issue = Issue("INTERNAL_ERROR", "block", f"{type(exc).__name__}: {exc}"[:300])
            self.store.update(doc_id, f"processing error: {type(exc).__name__}", status="failed",
                              issues=[issue.to_dict()])
            return self.store.get(doc_id)

    def retry(self, doc_id: str) -> dict:
        doc = self.store.get(doc_id)
        if doc["status"] != "failed":
            raise UploadError("only failed documents can be retried")
        self.store.update(doc_id, "retry requested", status="queued")
        self._queue.put(doc_id)
        return self.store.get(doc_id)

    # ------------------------------------------------------------------ background workers
    def start_workers(self, count: int | None = None) -> None:
        count = count or self.settings.workers
        if self._threads:
            return
        resumed = self.store.ids_with_status(*IN_PROGRESS)
        for doc_id in resumed:  # unfinished work from before a restart
            self.store.update(doc_id, "resumed after restart", status="queued")
            self._queue.put(doc_id)
        for n in range(max(1, count)):
            thread = threading.Thread(target=self._work, name=f"intake-worker-{n}", daemon=True)
            thread.start()
            self._threads.append(thread)
        logs.event(log, "workers started", workers=len(self._threads), resumed=len(resumed))

    def _work(self) -> None:
        while True:
            doc_id = self._queue.get()
            self._busy += 1
            try:
                self.process(doc_id)
            finally:
                self._busy -= 1
                self._queue.task_done()

    def run_queue(self) -> None:
        """Process everything queued, in this thread (tests, CLI)."""
        while not self._queue.empty():
            doc_id = self._queue.get()
            self.process(doc_id)
            self._queue.task_done()

    def worker_status(self) -> dict:
        return {"workers": sum(t.is_alive() for t in self._threads), "queued": self._queue.qsize(), "busy": self._busy}

    # ------------------------------------------------------------------ human actions
    def revalidate(self, doc_id: str, payload: dict) -> list[dict]:
        """Run the deterministic checks on a human-edited payload (no AI call)."""
        doc = self.store.get(doc_id)
        record = _payload_to_record(payload, doc["result"])
        issues, partner = check_record(record, self.partners, date.today())
        if payload.get("partner_code") and partner.partner_code != payload["partner_code"]:
            issues = [i for i in issues if not i.code.startswith("PARTNER")]
            if not any(p["partner_code"] == payload["partner_code"] for p in self.partners):
                issues.append(Issue("PARTNER_NOT_MATCHED", "block", f"{payload['partner_code']} is not in the master"))
            else:
                issues.append(Issue("PARTNER_OVERRIDDEN", "review",
                                    f"reviewer chose {payload['partner_code']}; the printed supplier matched "
                                    f"{partner.partner_code or 'no master entry'}", "partner_code"))
        issues += pipeline.duplicate_issues(record, payload.get("partner_code"), doc["sha256"],
                                            self._known_invoices(doc_id), set())
        return [i.to_dict() for i in issues]

    def approve(self, doc_id: str, payload: dict, reviewer: str, acknowledged: list[str]) -> dict:
        """Human approval. 'review' issues must be explicitly acknowledged; 'block' issues cannot be."""
        if self.store.get(doc_id)["status"] != "needs_review":
            raise UploadError("only documents waiting for review can be approved")
        with self._decide_lock:
            issues = self.revalidate(doc_id, payload)
            blocking = [i for i in issues if i["severity"] == "block"]
            unacknowledged = [i for i in issues if i["severity"] == "review" and i["code"] not in acknowledged]
            if blocking or unacknowledged:
                self.store.update(doc_id, "approval refused by checks", actor=reviewer, payload=payload, issues=issues)
                return {**self.store.get(doc_id), "refused": blocking + unacknowledged}
            self.store.update(doc_id, f"approved (checked: {', '.join(acknowledged) or 'nothing to check'})",
                              actor=reviewer, payload=payload, issues=issues)
            return self._register(doc_id, payload, actor=reviewer)

    def reject(self, doc_id: str, reviewer: str, reason: str) -> dict:
        self.store.update(doc_id, f"rejected: {reason}", actor=reviewer, status="rejected")
        logs.event(log, "rejected", doc_id=doc_id, reviewer=reviewer)
        return self.store.get(doc_id)

    def _register(self, doc_id: str, payload: dict, actor: str) -> dict:
        try:
            _status_code, body = self.api.register(payload)
        except Exception as exc:  # noqa: BLE001
            self.store.update(doc_id, f"accounting system unreachable: {exc}", actor=actor, status="needs_review",
                              api={"success": False, "error": {"code": "API_UNREACHABLE", "message": str(exc)}})
            logs.event(log, "accounting API unreachable", 40, doc_id=doc_id)
            return self.store.get(doc_id)
        if body.get("success"):
            status = "auto_registered" if actor == "auto" else "registered"
            self.store.update(doc_id, f"registered as {body['data']['accounting_id']}", actor=actor, status=status,
                              api=body)
            logs.event(log, "registered", doc_id=doc_id, accounting_id=body["data"]["accounting_id"], actor=actor)
        else:
            code = body["error"]["code"]
            status = "duplicate" if code == "DUPLICATE_INVOICE" else "needs_review"
            self.store.update(doc_id, f"accounting system refused: {code}", actor=actor, status=status, api=body)
            logs.event(log, "accounting API refused", doc_id=doc_id, code=code)
        return self.store.get(doc_id)


def log_doc(doc_id: str, filename: str, outcome: str, **fields) -> None:
    logs.event(log, "document " + outcome, doc_id=doc_id, file=filename, **fields)


def _payload_to_record(payload: dict, result: dict | None) -> dict:
    """Reverse of build_payload, keeping what only the extraction knows (header total, footer number, notes)."""
    original = (result or {}).get("record") or {}
    return {
        **original,
        "supplier_name": original.get("supplier_name"), "invoice_number": payload.get("invoice_number"),
        "issue_date": payload.get("issue_date"), "due_date": payload.get("due_date"),
        "lines": payload.get("lines") or [], "subtotal": payload.get("subtotal"),
        "tax_amount": payload.get("tax_amount"), "total_amount": payload.get("total_amount"),
        # Keep what only the paper says (boxed total, footer number, handwriting): if the reviewer's values
        # differ from the printed ones, or handwriting proposes a change, they must acknowledge it explicitly.
        "header_total": original.get("header_total"),
        "invoice_number_footer": original.get("invoice_number_footer"),
        "annotations": original.get("annotations") or [],
        "tax_breakdown": [],  # superseded by the per-code recalculation of the edited lines
        "normalization_problems": [],
    }


__all__ = ["IntakeService", "UploadError", "build_payload", "decide", "load_bytes"]
