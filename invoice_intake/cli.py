"""Command line entry point.

    python -m invoice_intake process invoices/     # read, check, auto-register what is safe
    python -m invoice_intake serve                 # review UI on :8000
    python -m invoice_intake reset                 # clear the ledger and the accounting API
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from .adapters.ingest import SUPPORTED


def _print_doc(doc: dict) -> None:
    payload = doc.get("payload") or {}
    issues = [i for i in (doc.get("issues") or []) if i["severity"] != "info"]
    api = (doc.get("api") or {}).get("data") or {}
    total = payload.get("total_amount")
    print(f"{doc['filename']:16} {doc['status']:16} {payload.get('partner_code') or '-':7} "
          f"{payload.get('invoice_number') or '-':14} {f'{total:,}' if isinstance(total, int) else '-':>11} JPY  "
          f"{api.get('accounting_id', '')}")
    for issue in issues:
        print(f"{'':18}- [{issue['severity']}] {issue['code']}: {issue['message']}")


def cmd_process(args) -> int:
    from .service import IntakeService
    service = IntakeService()
    paths = sorted(p for p in Path(args.path).iterdir() if p.suffix.lower() in SUPPORTED) \
        if Path(args.path).is_dir() else [Path(args.path)]
    for path in paths:
        _print_doc(service.ingest(path.name, path.read_bytes()))
    docs = service.store.list()
    counts = {}
    for d in docs:
        counts[d["status"]] = counts.get(d["status"], 0) + 1
    usd = sum(((d["result"] or {}).get("usage") or {}).get("usd_known", 0) for d in docs)
    print(f"\n{len(docs)} documents: " + ", ".join(f"{v} {k}" for k, v in sorted(counts.items()))
          + f"  |  LLM cost (priced models): ${usd:.4f}")
    return 0


def cmd_serve(args) -> int:
    import uvicorn
    uvicorn.run("invoice_intake.web.app:app", host=args.host, port=args.port, access_log=False)  # we log JSON ourselves
    return 0


def cmd_reset(_args) -> int:
    from .service import IntakeService
    service = IntakeService()
    service.store.reset()
    print("ledger cleared; accounting API:", service.api.reset())
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="invoice_intake")
    sub = parser.add_subparsers(dest="command", required=True)
    p = sub.add_parser("process", help="process a file or a folder of invoices")
    p.add_argument("path")
    p.set_defaults(func=cmd_process)
    s = sub.add_parser("serve", help="run the review UI")
    s.add_argument("--host", default="0.0.0.0")
    s.add_argument("--port", type=int, default=8000)
    s.set_defaults(func=cmd_serve)
    r = sub.add_parser("reset", help="clear the local ledger and the accounting API")
    r.set_defaults(func=cmd_reset)
    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
