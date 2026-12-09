"""Build the Cloudflare version into cloudflare/public/ (then `make deploy` publishes it).

    python scripts/build_cloudflare.py

1. copies the AI instructions and the partner master from the Python code (scripts/sync_cloudflare.py)
2. builds the site with node (cloudflare/build.mjs): screen, samples, pdf.js, bundled server
3. writes the benchmark page and its summary for the dashboard (invoice_intake/web/benchmark_page.py)
4. refuses to finish if the AI key appears anywhere in what would be published
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from invoice_intake.web import benchmark_page  # noqa: E402
from scripts import sync_cloudflare  # noqa: E402

OUT = ROOT / "cloudflare" / "public"


def secret_values() -> list[str]:
    values = [os.environ.get("LITOL_API_KEY", "")]
    env_file = ROOT / ".env"
    if env_file.exists():
        for line in env_file.read_text().splitlines():
            if line.startswith("LITOL_API_KEY="):
                values.append(line.split("=", 1)[1].strip().strip('"').strip("'"))
    return [v for v in values if len(v) >= 8]


def main() -> None:
    sync_cloudflare.main()
    subprocess.run(["node", "build.mjs"], cwd=ROOT / "cloudflare", check=True)
    (OUT / "benchmark.html").write_text(benchmark_page.render(chosen=benchmark_page.DEFAULT_SYSTEM), encoding="utf-8")
    (OUT / "benchmark-summary.json").write_text(json.dumps(benchmark_page.headline(chosen=benchmark_page.DEFAULT_SYSTEM)),
                                                encoding="utf-8")  # the dashboard card
    secrets = [v.encode() for v in secret_values()]
    leaks = [f for f in OUT.rglob("*") if f.is_file() and any(s in f.read_bytes() for s in secrets)]
    if leaks:
        sys.exit(f"STOPPED: the AI key was found in {', '.join(str(f.relative_to(OUT)) for f in leaks)}")
    files = sum(1 for f in OUT.rglob("*") if f.is_file())
    print(f"cloudflare/public ready: {files} files (checked: no AI key inside)")


if __name__ == "__main__":
    main()
