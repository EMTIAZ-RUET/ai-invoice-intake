"""Local ledger (SQLite): every document, what the AI read, what a human changed, and what the
accounting API answered. The accounting API keeps records in memory only, so this is the
durable audit trail -- the source for duplicate checks across restarts -- and the work queue
(documents in status 'queued' are picked up again after a restart)."""

from __future__ import annotations

import json
import sqlite3
import threading
import uuid
from datetime import UTC, datetime
from pathlib import Path

STATUSES = ("queued", "processing", "auto_registered", "registered", "needs_review", "duplicate", "rejected", "failed")
IN_PROGRESS = ("queued", "processing")

SCHEMA = """
CREATE TABLE IF NOT EXISTS documents (
    id TEXT PRIMARY KEY,
    filename TEXT NOT NULL,
    sha256 TEXT NOT NULL,
    status TEXT NOT NULL,           -- see STATUSES
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    result_json TEXT,               -- pipeline output (AI extraction, checks, decision)
    payload_json TEXT,              -- current payload (AI's, or after human edits)
    issues_json TEXT,
    api_json TEXT,                  -- last accounting API response
    audit_json TEXT NOT NULL DEFAULT '[]'
);
CREATE INDEX IF NOT EXISTS idx_documents_sha ON documents(sha256);
CREATE INDEX IF NOT EXISTS idx_documents_status ON documents(status);
"""


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


class Store:
    def __init__(self, path: Path):
        """path: the SQLite file, e.g. settings.data_dir / "ledger.sqlite3". Files and page images go next to it."""
        path.parent.mkdir(parents=True, exist_ok=True)
        self.files_dir = path.parent / "files"
        self.files_dir.mkdir(exist_ok=True)
        self.cache_dir = path.parent / "cache"
        self.cache_dir.mkdir(exist_ok=True)
        # One connection shared by the web threads and the workers: every access goes through this lock.
        self._lock = threading.RLock()
        self.db = sqlite3.connect(path, check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        with self._lock:
            self.db.execute("PRAGMA journal_mode=WAL")
            self.db.executescript(SCHEMA)

    # ------------------------------------------------------------------ writes
    def create(self, filename: str, sha256: str, data: bytes, status: str = "queued") -> str:
        doc_id = uuid.uuid4().hex[:12]
        (self.files_dir / f"{doc_id}{Path(filename).suffix.lower()}").write_bytes(data)
        with self._lock:
            self.db.execute(
                "INSERT INTO documents (id, filename, sha256, status, created_at, updated_at, audit_json) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                (doc_id, filename, sha256, status, _now(), _now(),
                 json.dumps([{"at": _now(), "actor": "system", "event": "received"}])))
            self.db.commit()
        return doc_id

    def update(self, doc_id: str, event: str, actor: str = "system", **fields) -> None:
        with self._lock:
            current = self.get(doc_id)
            audit = current["audit"] + [{"at": _now(), "actor": actor, "event": event}]
            columns = {"updated_at": _now(), "audit_json": json.dumps(audit, ensure_ascii=False)}
            for key, value in fields.items():
                if key == "status":
                    if value not in STATUSES:
                        raise ValueError(f"unknown status {value!r}")
                    columns["status"] = value
                else:
                    columns[f"{key}_json"] = json.dumps(value, ensure_ascii=False)
            sets = ", ".join(f"{k} = ?" for k in columns)
            self.db.execute(f"UPDATE documents SET {sets} WHERE id = ?", (*columns.values(), doc_id))
            self.db.commit()

    def reset(self) -> None:
        with self._lock:
            self.db.execute("DELETE FROM documents")
            self.db.commit()
        for folder in (self.files_dir, self.cache_dir):
            for f in folder.glob("*"):
                f.unlink()

    # ------------------------------------------------------------------ reads
    def get(self, doc_id: str) -> dict | None:
        with self._lock:
            row = self.db.execute("SELECT * FROM documents WHERE id = ?", (doc_id,)).fetchone()
        return self._row(row) if row else None

    def list(self) -> list[dict]:
        with self._lock:
            rows = self.db.execute("SELECT * FROM documents ORDER BY created_at, filename").fetchall()
        return [self._row(r) for r in rows]

    def ids_with_status(self, *statuses: str) -> list[str]:
        marks = ",".join("?" for _ in statuses)
        with self._lock:
            rows = self.db.execute(f"SELECT id FROM documents WHERE status IN ({marks}) ORDER BY created_at",
                                   statuses).fetchall()
        return [r["id"] for r in rows]

    def file_path(self, doc_id: str) -> Path | None:
        return next(self.files_dir.glob(f"{doc_id}.*"), None)

    def earlier_same_file(self, doc_id: str, sha256: str) -> dict | None:
        """An earlier upload of exactly the same bytes (any status but failed/rejected)."""
        with self._lock:
            row = self.db.execute(
                # rowid = insertion order (strict, unlike second-resolution timestamps)
                "SELECT * FROM documents WHERE sha256 = ? AND id != ? AND status NOT IN ('failed', 'rejected') "
                "AND rowid < (SELECT rowid FROM documents WHERE id = ?) ORDER BY rowid LIMIT 1",
                (sha256, doc_id, doc_id)).fetchone()
        return self._row(row) if row else None

    def active_payloads(self, exclude_id: str | None = None) -> list[dict]:
        """Invoices registered or waiting for review -- a new copy of any of these is a duplicate."""
        out = []
        for doc in self.list():
            if doc["id"] == exclude_id or doc["status"] in ("duplicate", "rejected", "failed", *IN_PROGRESS):
                continue
            if doc["payload"]:
                api = (doc["api"] or {}).get("data") or {}
                out.append({**doc["payload"], "accounting_id": api.get("accounting_id", f"pending review {doc['id']}")})
        return out

    @staticmethod
    def _row(row: sqlite3.Row) -> dict:
        d = dict(row)
        for key in ("result", "payload", "issues", "api", "audit"):
            raw = d.pop(f"{key}_json", None)
            d[key] = json.loads(raw) if raw else None
        return d
