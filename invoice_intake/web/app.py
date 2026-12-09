"""Review UI + JSON API (FastAPI)."""

from __future__ import annotations

import csv
import io
import secrets
import time
import uuid
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import Depends, FastAPI, File, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, Response
from pydantic import BaseModel

from .. import __version__, logs
from ..adapters.ingest import SUPPORTED, load_path
from ..service import IntakeService, UploadError
from ..settings import get_settings
from . import benchmark_page

STATIC = Path(__file__).parent / "static"
settings = get_settings()

logs.setup(settings.log_level)
log = logs.get("web")
_service: IntakeService | None = None


def service() -> IntakeService:
    global _service
    if _service is None:
        _service = IntakeService()
    return _service


@asynccontextmanager
async def lifespan(_app: FastAPI):
    for problem in settings.problems:
        logs.event(log, "configuration problem", 30, problem=problem)
    service().start_workers()
    yield


app = FastAPI(title="Invoice intake", version=__version__, lifespan=lifespan)


@app.middleware("http")
async def request_log(request: Request, call_next):
    rid = request.headers.get("X-Request-ID") or uuid.uuid4().hex[:12]
    token = logs.request_id.set(rid)
    started = time.monotonic()
    try:
        response = await call_next(request)
    except Exception:  # noqa: BLE001
        log.exception("unhandled error", extra={"fields": {"path": request.url.path}})
        response = JSONResponse({"detail": "Something went wrong on the server.", "request_id": rid}, status_code=500)
    response.headers["X-Request-ID"] = rid
    ms = round((time.monotonic() - started) * 1000)
    # Log actions, errors and slow requests; skip the UI's frequent read-only polling.
    if request.method != "GET" or response.status_code >= 400 or ms > 1000:
        logs.event(log, "request", method=request.method, path=request.url.path, status=response.status_code, ms=ms)
    logs.request_id.reset(token)
    return response


@app.exception_handler(UploadError)
async def upload_error(_request: Request, exc: UploadError):
    return JSONResponse({"detail": str(exc)}, status_code=400)


def guard(request: Request) -> None:
    """Actions that spend money or write to accounting need the reviewer password, when one is set."""
    token = settings.action_token
    if token and not secrets.compare_digest(request.headers.get("X-Action-Token", ""), token):
        raise HTTPException(401, "This action needs the reviewer token.")


class Approval(BaseModel):
    payload: dict
    reviewer: str
    acknowledged: list[str] = []


class Rejection(BaseModel):
    reviewer: str
    reason: str


def _summary(doc: dict) -> dict:
    payload = doc.get("payload") or {}
    result = doc.get("result") or {}
    return {
        "id": doc["id"], "filename": doc["filename"], "status": doc["status"],
        "decision": result.get("decision"), "partner_code": payload.get("partner_code"),
        "supplier_name": (result.get("record") or {}).get("supplier_name"),
        "invoice_number": payload.get("invoice_number"), "total_amount": payload.get("total_amount"),
        "issue_date": payload.get("issue_date"), "due_date": payload.get("due_date"),
        "open_issues": [i for i in (doc.get("issues") or []) if i["severity"] != "info"],
        "accounting_id": ((doc.get("api") or {}).get("data") or {}).get("accounting_id"),
        "usd": (result.get("usage") or {}).get("usd_known"), "processing_s": result.get("processing_s"),
        "created_at": doc["created_at"], "updated_at": doc["updated_at"],
    }


def _doc_or_404(doc_id: str) -> dict:
    doc = service().store.get(doc_id)
    if not doc:
        raise HTTPException(404, "No such document.")
    return doc


# ---------------------------------------------------------------------------- pages + health
@app.get("/", response_class=HTMLResponse)
def index():
    return HTMLResponse((STATIC / "index.html").read_text(encoding="utf-8"), headers={"Cache-Control": "no-cache"})


@app.get("/benchmark", response_class=HTMLResponse)
def benchmark():
    """How accurate each AI setup was on the sample invoices (from benchmark/results)."""
    page = benchmark_page.render(chosen=benchmark_page.system_key(list(settings.models)))
    return HTMLResponse(page, headers={"Cache-Control": "no-cache"})


@app.get("/benchmark-summary.json")
def benchmark_summary():
    """The production pipeline's key metrics, for the dashboard card."""
    return benchmark_page.headline(chosen=benchmark_page.system_key(list(settings.models)))


@app.get("/healthz")
def healthz():
    """Liveness: the process is up."""
    return {"ok": True, "version": __version__}


@app.get("/readyz")
def readyz():
    """Readiness: can we actually do the job? (accounting API reachable, configuration complete, workers alive)."""
    checks = {"config": list(settings.problems), "workers": service().worker_status()}
    try:
        checks["accounting_api"] = service().api.health()
    except Exception as exc:  # noqa: BLE001
        checks["accounting_api"] = f"unreachable: {exc}"
    ready = not checks["config"] and isinstance(checks["accounting_api"], dict) and checks["workers"]["workers"] > 0
    return JSONResponse({"ready": ready, **checks}, status_code=200 if ready else 503)


@app.get("/api/config")
def get_config():
    return {"version": __version__, "models": list(settings.models), "policy": settings.consensus_policy,
            "auto_register": settings.auto_register, "min_scan_dpi": settings.min_scan_dpi,
            "token_required": bool(settings.action_token), "problems": list(settings.problems), "readonly": False}


# ---------------------------------------------------------------------------- documents
@app.get("/api/documents")
def list_documents():
    return [_summary(d) for d in service().store.list()]


@app.get("/api/stats")
def stats():
    docs = service().store.list()
    by_status: dict[str, int] = {}
    for d in docs:
        by_status[d["status"]] = by_status.get(d["status"], 0) + 1
    usages = [((d["result"] or {}).get("usage") or {}) for d in docs]
    times = [(d["result"] or {}).get("processing_s") for d in docs if (d["result"] or {}).get("processing_s")]
    registered = [d for d in docs if d["status"] in ("auto_registered", "registered")]
    return {
        "total": len(docs), "by_status": by_status,
        "usd_known": round(sum(u.get("usd_known", 0) for u in usages), 6),
        "avg_processing_s": round(sum(times) / len(times), 1) if times else None,
        "registered_amount": sum((d["payload"] or {}).get("total_amount") or 0 for d in registered),
        "workers": service().worker_status(),
    }


@app.get("/api/documents/{doc_id}")
def get_document(doc_id: str):
    doc = _doc_or_404(doc_id)
    return {**doc, "summary": _summary(doc), "partners": service().partners}


@app.get("/api/documents/{doc_id}/pages/{page}.jpg")
def page_image(doc_id: str, page: int):
    store = service().store
    cached = store.cache_dir / f"{doc_id}_p{page}.jpg"
    if not cached.exists():
        path = store.file_path(doc_id)
        if not path:
            raise HTTPException(404, "File missing.")
        doc = load_path(path)
        if page < 0 or page >= len(doc.pages_jpeg):
            raise HTTPException(404, "No such page.")
        for n, jpeg in enumerate(doc.pages_jpeg):  # render once, serve from disk afterwards
            (store.cache_dir / f"{doc_id}_p{n}.jpg").write_bytes(jpeg)
    return FileResponse(cached, media_type="image/jpeg", headers={"Cache-Control": "private, max-age=86400"})


@app.get("/api/documents/{doc_id}/file")
def original_file(doc_id: str):
    doc = _doc_or_404(doc_id)
    path = service().store.file_path(doc_id)
    if not path:
        raise HTTPException(404, "File missing.")
    return FileResponse(path, filename=doc["filename"])


@app.post("/api/upload", dependencies=[Depends(guard)])
async def upload(files: list[UploadFile] = File(...)):
    out = []
    for f in files:
        out.append(_summary(service().submit(f.filename or "upload", await f.read())))
    return out


@app.post("/api/process-inbox", dependencies=[Depends(guard)])
def process_inbox():
    inbox = settings.inbox_dir
    paths = sorted(p for p in inbox.iterdir() if p.suffix.lower() in SUPPORTED) if inbox.is_dir() else []
    return [_summary(service().submit(p.name, p.read_bytes())) for p in paths]


@app.post("/api/documents/{doc_id}/validate")
def validate(doc_id: str, body: dict):
    _doc_or_404(doc_id)
    return service().revalidate(doc_id, body["payload"])


@app.post("/api/documents/{doc_id}/approve", dependencies=[Depends(guard)])
def approve(doc_id: str, body: Approval):
    _doc_or_404(doc_id)
    if not body.reviewer.strip():
        raise HTTPException(400, "Please type your name (it is saved in the history).")
    return service().approve(doc_id, body.payload, body.reviewer.strip(), body.acknowledged)


@app.post("/api/documents/{doc_id}/reject", dependencies=[Depends(guard)])
def reject(doc_id: str, body: Rejection):
    _doc_or_404(doc_id)
    return service().reject(doc_id, body.reviewer.strip() or "unknown", body.reason)


@app.post("/api/documents/{doc_id}/retry", dependencies=[Depends(guard)])
def retry(doc_id: str):
    _doc_or_404(doc_id)
    return _summary(service().retry(doc_id))


@app.post("/api/reset", dependencies=[Depends(guard)])
def reset():
    if service().worker_status()["busy"] or service().worker_status()["queued"]:
        raise HTTPException(409, "Please wait until all invoices are read, then reset.")
    service().store.reset()
    return {"ledger": "cleared", "accounting_api": service().api.reset()}


@app.get("/api/export.csv")
def export_csv():
    buf = io.StringIO()
    buf.write("﻿")  # BOM so Excel opens Japanese text correctly
    w = csv.writer(buf)
    w.writerow(["filename", "status", "partner_code", "invoice_number", "issue_date", "due_date", "total_amount",
                "accounting_id", "open_issues"])
    for d in service().store.list():
        p = d.get("payload") or {}
        s = _summary(d)
        w.writerow([d["filename"], d["status"], p.get("partner_code"), p.get("invoice_number"), p.get("issue_date"),
                    p.get("due_date"), p.get("total_amount"), s["accounting_id"],
                    "; ".join(i["code"] for i in s["open_issues"])])
    return Response(buf.getvalue(), media_type="text/csv; charset=utf-8",
                    headers={"Content-Disposition": "attachment; filename=invoices.csv"})
