"""Copy what the Cloudflare version must share with the Python app, so they cannot drift apart:
  - the AI instructions (invoice_intake/core/extract.py)        -> cloudflare/src/core/prompt.js
  - the partner master of the accounting system (accounting_api.py, unchanged) -> cloudflare/src/core/master.js
The parity tests fail if these differ from Python.

    python scripts/sync_cloudflare.py
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from invoice_intake.core.extract import PROMPT, TEXT_LAYER_HINT  # noqa: E402

CORE = ROOT / "cloudflare" / "src" / "core"


def main() -> None:
    import accounting_api

    (CORE / "prompt.js").write_text(
        "// Generated from invoice_intake/core/extract.py by scripts/sync_cloudflare.py - do not edit by hand.\n"
        f"export const PROMPT = {json.dumps(PROMPT, ensure_ascii=False)};\n"
        f"export const TEXT_LAYER_HINT = {json.dumps(TEXT_LAYER_HINT, ensure_ascii=False)};\n")
    (CORE / "master.js").write_text(
        "// Generated from accounting_api.py by scripts/sync_cloudflare.py - do not edit by hand.\n"
        f"export const PARTNERS = {json.dumps(accounting_api.PARTNERS, ensure_ascii=False, indent=2)};\n")
    print("wrote cloudflare/src/core/prompt.js and cloudflare/src/core/master.js")


if __name__ == "__main__":
    main()
