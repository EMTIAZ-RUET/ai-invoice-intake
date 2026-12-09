"""Benchmark extraction accuracy, routing safety, cost and latency per model and per ensemble.

    python -m benchmark.run_benchmark --models deepseek/deepseek-v4.1-flash,zhipu/glm-5.3-flash
    python -m benchmark.run_benchmark --score-only          # re-score cached calls, no spend

Every model call is cached in benchmark/cache/calls.jsonl keyed by (variant, file, model, rep),
so the run is resumable and re-scoring is free. Ground truth (benchmark/ground_truth.json) is labelled
independently of the benchmarked models and verified by arithmetic tests; see its _comment.

Variants: "clean" = the files as delivered; "lowres" and "skew" are synthetic degradations of
the same pages (no text layer), because 12 clean samples are too easy to separate models.
"""

from __future__ import annotations

import argparse
import io
import itertools
import json
import random
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from PIL import Image, ImageEnhance, ImageFilter

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from invoice_intake.adapters.ingest import load_path  # noqa: E402
from invoice_intake.adapters.llm import GatewayClient  # noqa: E402
from invoice_intake.core import consensus, pipeline  # noqa: E402
from invoice_intake.core.document import Document  # noqa: E402
from invoice_intake.core.extract import build_messages, extract_with_model, normalize_extraction  # noqa: E402
from invoice_intake.core.normalize import comparable_text  # noqa: E402
from invoice_intake.settings import get_settings  # noqa: E402

SETTINGS = get_settings()

GT_PATH = ROOT / "benchmark" / "ground_truth.json"
CACHE = ROOT / "benchmark" / "cache" / "calls.jsonl"
OUT_DIR = ROOT / "benchmark" / "results"
INVOICES = ROOT / "invoices"
PARTNERS = json.loads((ROOT / "benchmark" / "partners.json").read_text())
HEADER_FIELDS = ["partner_code", "invoice_number", "issue_date", "due_date", "header_total",
                 "subtotal", "tax_amount", "total_amount"]
LINE_FIELDS = ["description", "quantity", "unit", "unit_price", "amount", "tax_code"]
_lock = threading.Lock()


def load_gt() -> dict:
    gt = {k: v for k, v in json.loads(GT_PATH.read_text()).items() if not k.startswith("_")}
    for v in gt.values():
        if v["lines"] == "GENERATED:jig26":
            v["lines"] = [{"description": f"治具部材 No.{i:03d}", "quantity": q, "unit": "個",
                           "unit_price": 930 + 130 * (i - 1), "amount": q * (930 + 130 * (i - 1)), "tax_code": "T10"}
                          for i, q in zip(range(1, 27), range(6, 32))]
    return gt


# ---------------------------------------------------------------- degraded variants
def _degrade(jpeg: bytes, kind: str, seed: int) -> bytes:
    rnd = random.Random(seed)
    img = Image.open(io.BytesIO(jpeg)).convert("L")
    if kind == "lowres":  # cheap copier at low dpi + heavy compression
        w, h = img.size
        img = img.resize((int(w * 0.45), int(h * 0.45)), Image.BILINEAR)
        quality = 30
    elif kind == "skew":  # crooked, slightly blurred, low-contrast, speckled scan
        img = img.rotate(rnd.uniform(2.0, 3.5) * rnd.choice([-1, 1]), resample=Image.BICUBIC, expand=True, fillcolor=235)
        img = img.filter(ImageFilter.GaussianBlur(1.1))
        img = ImageEnhance.Contrast(img).enhance(0.6)
        noise = Image.effect_noise(img.size, 28)
        img = Image.blend(img, noise, 0.12)
        quality = 55
    else:
        raise ValueError(kind)
    buf = io.BytesIO()
    img.convert("RGB").save(buf, format="JPEG", quality=quality)
    return buf.getvalue()


def documents(variant: str) -> dict[str, Document]:
    docs = {}
    for i, path in enumerate(sorted(INVOICES.iterdir())):
        if path.name not in GT:
            continue
        doc = load_path(path)
        if variant != "clean":
            pages = [_degrade(p, variant, seed=i * 10 + j) for j, p in enumerate(doc.pages_jpeg)]
            doc = Document(doc.filename, doc.sha256 + f":{variant}", pages, None, "image")
        docs[path.name] = doc
    return docs


# ---------------------------------------------------------------- calls + cache
def prompt_id(doc: Document) -> str:
    """Fingerprint of the exact instructions a document is sent with (prompt + text layer)."""
    import hashlib
    return hashlib.sha256(build_messages(doc)[0]["content"][0]["text"].encode()).hexdigest()[:12]


def load_cache() -> dict:
    cache = {}
    if CACHE.exists():
        for line in CACHE.read_text().splitlines():
            row = json.loads(line)
            cache[(row["variant"], row["file"], row["model"], row["rep"])] = row
    return cache


def run_calls(models, variants, reps, workers):
    cache = load_cache()
    CACHE.parent.mkdir(parents=True, exist_ok=True)
    jobs = []
    for variant in variants:
        docs = documents(variant)
        for name, doc in docs.items():
            for model in models:
                for rep in range(reps):
                    key = (variant, name, model, rep)
                    cached = cache.get(key)
                    if cached and not cached.get("error") and cached.get("prompt_id", prompt_id(doc)) == prompt_id(doc):
                        continue
                    jobs.append((key, doc))
    print(f"{len(jobs)} calls to make ({len(cache)} cached)", flush=True)
    chat = GatewayClient(SETTINGS) if jobs else None

    def work(job):
        (variant, name, model, rep), doc = job
        started = time.monotonic()
        result = extract_with_model(doc, model, chat)
        row = {"variant": variant, "file": name, "model": model, "rep": rep, "prompt_id": prompt_id(doc),
               "raw": result["raw"],
               "usage": result["usage"], "error": result["error"], "wall_s": round(time.monotonic() - started, 1)}
        with _lock:
            with CACHE.open("a") as f:
                f.write(json.dumps(row, ensure_ascii=False) + "\n")
        status = "ERR " + result["error"][:90] if result["error"] else "ok"
        print(f"  {variant:6} {name:15} {model:32} {status}", flush=True)

    with ThreadPoolExecutor(max_workers=workers) as pool:
        list(pool.map(work, jobs))


# ---------------------------------------------------------------- scoring
def score_extraction(normalized: dict | None, partner_code, gt: dict) -> dict:
    fields = {}
    if normalized is None:
        n_lines = len(gt["lines"])
        return {"correct": 0, "total": len(HEADER_FIELDS) + 1 + n_lines * len(LINE_FIELDS), "fields": {}, "exact": False,
                "money_exact": False}
    got = {**normalized, "partner_code": partner_code}
    for f in HEADER_FIELDS:
        fields[f] = got.get(f) == gt.get(f)
    lines = normalized["lines"]
    fields["line_count"] = len(lines) == len(gt["lines"])
    for i, gl in enumerate(gt["lines"]):
        line = lines[i] if i < len(lines) else {}
        for f in LINE_FIELDS:
            if f == "description":
                ok = comparable_text(line.get(f)) == comparable_text(gl[f])
            else:
                ok = line.get(f) == gl[f]
            fields[f"lines[{i}].{f}"] = ok
    money = [k for k in fields if k not in ("partner_code",) and not k.endswith(".description") and not k.endswith(".unit")]
    return {"correct": sum(fields.values()), "total": len(fields), "fields": fields,
            "exact": all(fields.values()), "money_exact": all(fields[k] for k in money) and fields["partner_code"]}


def payload_matches_gt(payload: dict | None, gt: dict) -> bool:
    if not payload:
        return False
    keys = ["partner_code", "invoice_number", "issue_date", "due_date", "subtotal", "tax_amount", "total_amount"]
    if any(payload.get(k) != gt.get(k) for k in keys):
        return False
    if len(payload["lines"]) != len(gt["lines"]):
        return False
    return all(all(pl.get(k) == gl[k] for k in ("quantity", "unit_price", "amount", "tax_code"))
               for pl, gl in zip(payload["lines"], gt["lines"]))


def handwriting_flags(normalized: dict | None) -> set[str]:
    if not normalized:
        return set()
    return {a["affects_field"] for a in normalized.get("annotations", []) if a["affects_field"] not in ("none", "")}


def evaluate_system(name: str, variant: str, rep: int, models: list[str], rows: dict, docs: dict,
                    cascade: bool) -> dict:
    """Run the real pipeline decision logic over cached model outputs for one variant, in file order,
    so the duplicate guard sees earlier documents exactly as it would in production."""
    registry, per_doc, usd, usd_complete, calls, latency = [], [], 0.0, True, 0, []
    for fname in sorted(docs):
        gt = GT[fname]
        exts = []
        order = models[:2] if cascade else models
        for model in order:
            exts.append(_as_extraction(rows.get((variant, fname, model, rep)), model))
        if cascade and len(models) > 2:
            ok = [e for e in exts if e["normalized"]]
            if len(ok) < 2 or consensus.disagreements(consensus.combine(ok)["agreement"]):
                exts.append(_as_extraction(rows.get((variant, fname, models[2], rep)), models[2]))
        result = pipeline.process(docs[fname], PARTNERS, exts, registered=registry, require_cross_check=len(models) > 1,
                                  policy=SETTINGS.consensus_policy, min_scan_dpi=SETTINGS.min_scan_dpi)
        if result["decision"] != "duplicate" and result["payload"]:
            registry.append(result["payload"])
        u = result["usage"]
        usd += u["usd_known"]
        usd_complete &= u["usd_complete"]
        calls += u["calls"]
        latency.append(u["max_latency_s"])
        partner_code = (result["partner"] or {}).get("partner_code")
        ext_score = score_extraction(result["record"], partner_code, gt)
        auto = result["decision"] == "auto_register"
        unsafe = auto and (gt["expected_decision"] != "auto_register" or not payload_matches_gt(result["payload"], gt))
        hw = handwriting_flags(result["record"])
        per_doc.append({
            "file": fname, "decision": result["decision"], "expected": gt["expected_decision"],
            "decision_ok": result["decision"] == gt["expected_decision"], "unsafe_auto": unsafe,
            "extraction": {k: ext_score[k] for k in ("correct", "total", "exact", "money_exact")},
            "wrong_fields": [k for k, v in ext_score["fields"].items() if not v],
            "handwriting_flags": sorted(hw), "calls": u["calls"],
            "issues": [i["code"] for i in result["issues"] if i["severity"] != "info"],
        })
    n = len(per_doc)
    hw_target = [d for d in per_doc if GT[d["file"]]["handwritten_field_change"]]
    hw_others = [d for d in per_doc if not GT[d["file"]]["handwritten_field_change"]]
    return {
        "system": name, "variant": variant, "rep": rep, "models": models, "cascade": cascade,
        "field_accuracy": sum(d["extraction"]["correct"] for d in per_doc) / sum(d["extraction"]["total"] for d in per_doc),
        "doc_exact": sum(d["extraction"]["exact"] for d in per_doc) / n,
        "doc_money_exact": sum(d["extraction"]["money_exact"] for d in per_doc) / n,
        "decision_accuracy": sum(d["decision_ok"] for d in per_doc) / n,
        "unsafe_auto_registrations": sum(d["unsafe_auto"] for d in per_doc),
        "auto_rate": sum(d["decision"] == "auto_register" for d in per_doc) / n,
        # strict: the flag must name the field the handwriting actually changes (08: due_date)
        "handwriting_recall": (sum(GT[d["file"]]["handwritten_field_change"]["field"] in d["handwriting_flags"]
                                   for d in hw_target) / len(hw_target)) if hw_target else None,
        "handwriting_routed_to_review": (sum(d["decision"] != "auto_register" for d in hw_target) / len(hw_target))
                                        if hw_target else None,
        "handwriting_false_alarms": sum(bool(d["handwriting_flags"]) for d in hw_others),
        "usd_per_invoice": usd / n, "usd_complete": usd_complete, "calls_per_invoice": calls / n,
        "p50_latency_s": sorted(latency)[n // 2], "max_latency_s": max(latency),
        "docs": per_doc,
    }


def _as_extraction(row: dict | None, model: str) -> dict:
    if not row or row.get("error") or row.get("raw") is None:
        return {"model": model, "raw": None, "normalized": None, "usage": (row or {}).get("usage"),
                "error": (row or {}).get("error", "not run")}
    try:
        normalized = normalize_extraction(row["raw"])
    except Exception as exc:  # noqa: BLE001
        return {"model": model, "raw": row["raw"], "normalized": None, "usage": row["usage"], "error": str(exc)}
    return {"model": model, "raw": row["raw"], "normalized": normalized, "usage": row["usage"], "error": None}


def score(models, variants, reps):
    rows = load_cache()
    systems = [(m.split("/")[-1], [m], False) for m in models]
    for a, b in itertools.combinations(models, 2):
        systems.append((f"pair:{a.split('/')[-1]}+{b.split('/')[-1]}", [a, b], False))
    for trio in itertools.permutations(models, 3):
        systems.append((f"cascade:{'+'.join(m.split('/')[-1] for m in trio[:2])}>{trio[2].split('/')[-1]}",
                        list(trio), True))
    results = []
    for variant in variants:
        docs = documents(variant)
        for rep in range(reps):
            for name, ms, cascade in systems:
                if all(any((variant, f, m, rep) in rows for f in docs) for m in ms):
                    results.append(evaluate_system(name, variant, rep, ms, rows, docs, cascade))
    return results


def aggregate(results):
    table = {}
    for r in results:
        table.setdefault(r["system"], []).append(r)
    summary = []
    keys = ["field_accuracy", "doc_exact", "doc_money_exact", "decision_accuracy", "auto_rate",
            "usd_per_invoice", "calls_per_invoice", "p50_latency_s"]
    for name, runs in table.items():
        row = {"system": name, "models": runs[0]["models"], "cascade": runs[0]["cascade"], "runs": len(runs),
               "variants": sorted({r["variant"] for r in runs})}
        for k in keys:
            row[k] = sum(r[k] for r in runs) / len(runs)
        row["unsafe_auto_registrations"] = sum(r["unsafe_auto_registrations"] for r in runs)
        hw = [r["handwriting_recall"] for r in runs if r["handwriting_recall"] is not None]
        row["handwriting_recall"] = sum(hw) / len(hw) if hw else None
        row["handwriting_false_alarms"] = sum(r["handwriting_false_alarms"] for r in runs)
        row["usd_complete"] = all(r["usd_complete"] for r in runs)
        row["by_variant"] = {r["variant"]: {k: r[k] for k in ("field_accuracy", "doc_exact", "decision_accuracy",
                                                               "unsafe_auto_registrations")} for r in runs}
        summary.append(row)
    summary.sort(key=lambda r: (r["unsafe_auto_registrations"], -r["decision_accuracy"], -r["field_accuracy"],
                                r["usd_per_invoice"]))
    return summary


def write_report(summary, results):
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    (OUT_DIR / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=1))
    (OUT_DIR / "per_document.json").write_text(json.dumps(results, ensure_ascii=False, indent=1))
    lines = ["# Benchmark leaderboard", "",
             "Sorted by: unsafe auto-registrations (lower is better), then routing accuracy, field accuracy, cost.",
             "Variants averaged: " + ", ".join(sorted({v for s in summary for v in s["variants"]})), "",
             "| System | Unsafe auto | Routing acc. | Field acc. | Docs exact | Auto rate | HW recall | HW false alarms "
             "| USD / invoice | Calls / inv. | p50 s |",
             "|---|---|---|---|---|---|---|---|---|---|---|"]
    for s in summary:
        usd = f"{s['usd_per_invoice']:.5f}" + ("" if s["usd_complete"] else "*")
        hw = "-" if s["handwriting_recall"] is None else f"{s['handwriting_recall']:.0%}"
        lines.append(f"| {s['system']} | {s['unsafe_auto_registrations']} | {s['decision_accuracy']:.1%} | "
                     f"{s['field_accuracy']:.2%} | {s['doc_exact']:.1%} | {s['auto_rate']:.0%} | {hw} | "
                     f"{s['handwriting_false_alarms']} | {usd} | {s['calls_per_invoice']:.2f} | {s['p50_latency_s']:.1f} |")
    lines += ["", "\\* includes a model whose Litol price is not published; only priced calls are counted.", ""]
    (OUT_DIR / "LEADERBOARD.md").write_text("\n".join(lines))
    print("\n".join(lines))


GT = load_gt()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--models", default=",".join(SETTINGS.models))
    ap.add_argument("--variants", default="clean,lowres,skew")
    ap.add_argument("--reps", type=int, default=1)
    ap.add_argument("--workers", type=int, default=2)
    ap.add_argument("--score-only", action="store_true")
    ap.add_argument("--stale", default="", help="comma-separated files whose cached calls predate a prompt change")
    args = ap.parse_args()
    models = [m for m in args.models.split(",") if m]
    variants = [v for v in args.variants.split(",") if v]
    if args.stale:
        stale = set(args.stale.split(","))
        kept = [l for l in CACHE.read_text().splitlines()
                if json.loads(l)["file"] not in stale or json.loads(l)["variant"] != "clean" or "prompt_id" in json.loads(l)]
        CACHE.write_text("\n".join(kept) + "\n")
    if not args.score_only:
        run_calls(models, variants, args.reps, args.workers)
    results = score(models, variants, args.reps)
    write_report(aggregate(results), results)


if __name__ == "__main__":
    main()
