"""The benchmark page: an evaluation report of every extraction pipeline on the sample invoices.

- `render()`  : the full page, used by the app (`GET /benchmark`) and the Cloudflare build
                (scripts/build_cloudflare.py), so both show the same report.
- `headline()`: the few numbers the dashboard card shows (`GET /benchmark-summary.json`).
- `evaluate()`: classification metrics computed from the per-document results.

Task framing: each test case is one invoice under one input condition. The pipeline predicts one of three
classes (auto-register / human review / duplicate). The positive class is auto-register, because a false
positive there is the costly error: wrong data written to accounting. Pure HTML + a little inline JS.
"""

from __future__ import annotations

import html
import json
from collections import Counter
from pathlib import Path

RESULTS = Path(__file__).resolve().parents[2] / "benchmark" / "results"
DEFAULT_SYSTEM = "cascade:deepseek-v4.1-flash+glm-5.3-flash>minimax-m3"

MODEL_NAMES = {"deepseek-v4.1-flash": "DeepSeek V4.1 Flash", "glm-5.3-flash": "GLM 5.3 Flash", "minimax-m3": "MiniMax M3"}
VARIANTS = [  # key, English, Japanese, how the input was degraded (en, ja)
    ("clean", "Clean", "クリーン", "Original files, no augmentation.", "元のファイル（加工なし）。"),
    ("skew", "Skewed + noise", "傾き＋ノイズ",
     "Rotated 2–3.5°, Gaussian blur, 0.6× contrast, sensor noise, JPEG q55.",
     "2〜3.5°回転、ガウスぼかし、コントラスト0.6倍、ノイズ、JPEG品質55。"),
    ("lowres", "Low-resolution", "低解像度",
     "Downsampled to 45% (about 70 dpi), JPEG q30.", "45%に縮小（約70dpi）、JPEG品質30。"),
]
CLASSES = [  # key, English, Japanese
    ("auto_register", "Auto-register", "自動登録"),
    ("needs_review", "Human review", "人の確認"),
    ("duplicate", "Duplicate", "重複"),
]
CLASS_NAME = {k: en for k, en, _ in CLASSES}
ISSUE_NAMES = {  # why a case was routed to a person (the check that fired)
    "LOW_RESOLUTION_SCAN": "low-resolution guard", "MODEL_DISAGREEMENT": "model disagreement",
    "PARTNER_NOT_MATCHED": "unknown supplier", "PARTNER_UNCERTAIN": "uncertain supplier match",
    "INVOICE_NUMBER_INCONSISTENT": "invoice no. mismatch", "UNREADABLE_VALUE": "unreadable value",
    "SUBTOTAL_MISMATCH": "subtotal mismatch", "TOTAL_MISMATCH": "total mismatch",
    "HANDWRITTEN_CHANGE": "handwriting detected", "DUPLICATE_INVOICE": "duplicate guard",
}


def system_key(models: list[str]) -> str:
    short = [m.split("/")[-1] for m in models]
    if not short:
        return ""
    if len(short) >= 3:
        return f"cascade:{short[0]}+{short[1]}>{short[2]}"
    return "pair:" + "+".join(short) if len(short) == 2 else short[0]


def load() -> tuple[list[dict], list[dict]]:
    def read(name):
        p = RESULTS / name
        return json.loads(p.read_text()) if p.exists() else []
    return read("summary.json"), read("per_document.json")


def _name(m: str) -> str:
    return MODEL_NAMES.get(m, m)


def describe(system: str) -> tuple[str, str, str]:
    """(title, architecture in English, in Japanese)"""
    kind, _, rest = system.partition(":") if ":" in system else ("single", "", system)
    if kind == "cascade":
        pair, _, judge = rest.partition(">")
        a, b = pair.split("+")
        return f"{_name(a)} + {_name(b)}", f"Cascade: 2 models vote; {_name(judge)} decides ties.", \
            f"カスケード：2モデルが投票し、不一致は{_name(judge)}が判定。"
    if kind == "pair":
        a, b = rest.split("+")
        return f"{_name(a)} + {_name(b)}", "Ensemble: 2 models; any disagreement goes to human review.", \
            "アンサンブル：2モデル、不一致は人の確認へ。"
    return _name(rest), "Single model, no cross-check.", "単一モデル（相互チェックなし）。"


def _t(en: str, ja: str, tag: str = "span", cls: str = "") -> str:
    c = f' class="{cls}"' if cls else ""
    return f'<{tag}{c} data-ja="{html.escape(ja)}" data-en="{html.escape(en)}">{html.escape(en)}</{tag}>'


def _pct(x: float | None, digits: int = 0) -> str:
    return "–" if x is None else f"{x * 100:.{digits}f}%"


def _usd(r: dict) -> str:
    if not r["usd_complete"] and not r["usd_per_invoice"]:
        return "n/a*"  # every call was to a model whose price is not published
    return f"${r['usd_per_invoice']:.4f}" + ("" if r["usd_complete"] else "+")


# ------------------------------------------------------------------------------------------- metrics
def _cases(per_doc: list[dict], system: str, variant: str | None = None) -> list[dict]:
    """Test cases of one pipeline (first run), optionally one input condition only."""
    return [d for r in per_doc if r["system"] == system and r.get("rep", 0) == 0
            and (variant is None or r["variant"] == variant) for d in r["docs"]]


def evaluate(cases: list[dict]) -> dict:
    """Classification metrics with auto-register as the positive class.

    FP = auto-registered but should not have been (or registered with wrong data): the costly error.
    FN = should have been auto-registered but went to a person: safe, costs reviewer time."""
    n = len(cases)
    predicted_pos = [d for d in cases if d["decision"] == "auto_register"]
    fp = sum(1 for d in predicted_pos if d.get("unsafe_auto"))
    tp = len(predicted_pos) - fp
    actual_pos = [d for d in cases if d["expected"] == "auto_register"]
    fn = sum(1 for d in actual_pos if d["decision"] != "auto_register")
    fields_ok = sum(d["extraction"]["correct"] for d in cases)
    fields = sum(d["extraction"]["total"] for d in cases)
    return {
        "n": n, "tp": tp, "fp": fp, "fn": fn,
        "accuracy": sum(d["decision_ok"] for d in cases) / n if n else None,
        "precision": tp / len(predicted_pos) if predicted_pos else None,
        "recall": tp / len(actual_pos) if actual_pos else None,
        "field_accuracy": fields_ok / fields if fields else None,
        "exact_match": sum(d["extraction"]["exact"] for d in cases) / n if n else None,
        "confusion": Counter((d["expected"], d["decision"]) for d in cases),
    }


def headline(chosen: str = DEFAULT_SYSTEM, summary: list[dict] | None = None,
             per_doc: list[dict] | None = None) -> dict:
    """The dashboard card: the production pipeline's key metrics."""
    if summary is None or per_doc is None:
        summary, per_doc = load()
    if not summary:
        return {}
    best = next((r for r in summary if r["system"] == chosen), summary[0])
    m = evaluate(_cases(per_doc, best["system"]))
    clean = [v for v in ("clean", "skew") if v in best["by_variant"]]
    return {
        "pipeline": describe(best["system"])[0], "pipelines": len(summary), "test_cases": m["n"],
        "precision": m["precision"], "recall": m["recall"], "false_positives": m["fp"],
        "field_accuracy": best["field_accuracy"], "exact_match": best["doc_exact"],
        "accuracy_clean": min(best["by_variant"][v]["decision_accuracy"] for v in clean) if clean else None,
        "usd_per_invoice": _usd(best), "p50_latency_s": best["p50_latency_s"],
    }


# ------------------------------------------------------------------------------------------- page
def render(chosen: str = DEFAULT_SYSTEM, summary: list[dict] | None = None, per_doc: list[dict] | None = None,
           back_href: str = "/") -> str:
    if summary is None or per_doc is None:
        summary, per_doc = load()
    if not summary:
        return _page(back_href, '<section class="card empty">' + _t(
            "No benchmark results yet. Run: make bench", "ベンチマーク結果がまだありません。実行: make bench", "p") + "</section>")
    best = next((r for r in summary if r["system"] == chosen), summary[0])
    chosen = best["system"]
    variants = [v for v in VARIANTS if _cases(per_doc, chosen, v[0])]
    overall = evaluate(_cases(per_doc, chosen))
    by_variant = {v[0]: evaluate(_cases(per_doc, chosen, v[0])) for v in variants}
    metrics_of = {r["system"]: evaluate(_cases(per_doc, r["system"])) for r in summary}
    n_docs = len({d["file"] for d in _cases(per_doc, chosen)})
    title, how_en, how_ja = describe(chosen)
    body = "".join([
        _hero(summary, n_docs, len(variants), overall["n"]),
        _production_card(best, overall, title, how_en, how_ja),
        _confusion_section(overall, by_variant, variants),
        _robustness_section(best, by_variant, variants),
        _comparison_section(summary, chosen, metrics_of),
        _error_analysis(per_doc, chosen, variants),
        _methodology(variants),
    ])
    return _page(back_href, body)


def _hero(summary, n_docs, n_variants, n_cases) -> str:
    return f"""
<section class="hero">
  {_t("Model evaluation", "モデル評価", tag="div", cls="eyebrow")}
  {_t("Invoice extraction benchmark", "請求書読み取りベンチマーク", tag="h1")}
  {_t(f"{len(summary)} pipelines (single models, ensembles and cascades) evaluated on a labelled test set of "
      f"{n_docs} invoices × {n_variants} input conditions = {n_cases} test cases per pipeline.",
      f"{len(summary)}種類のパイプライン（単一モデル・アンサンブル・カスケード）を、正解付きテストセット"
      f"（請求書{n_docs}件×入力条件{n_variants}種＝パイプラインあたり{n_cases}ケース）で評価。", tag="p")}
</section>"""


def _production_card(best, m, title, how_en, how_ja) -> str:
    tiles = [
        ("ok", "shield", _pct(m["precision"]), ("Precision", "適合率"),
         (f"Of {m['tp'] + m['fp']} auto-registered, {m['tp']} were correct. False positives: {m['fp']}.",
          f"自動登録{m['tp'] + m['fp']}件中{m['tp']}件が正解。偽陽性：{m['fp']}件。")),
        ("", "target", _pct(m["recall"]), ("Recall", "再現率"),
         (f"Of {m['tp'] + m['fn']} invoices that could be auto-registered, {m['tp']} were. "
          f"The {m['fn']} misses went to human review.",
          f"自動登録できた{m['tp'] + m['fn']}件中{m['tp']}件を自動登録。見逃し{m['fn']}件は人の確認へ。")),
        ("", "check", _pct(best["field_accuracy"], 1), ("Field-level accuracy", "項目単位の正解率"),
         (f"Every field (supplier, numbers, dates, line items) vs ground truth. Exact match per invoice: {_pct(best['doc_exact'])}.",
          f"全項目（取引先・番号・日付・明細）を正解と比較。請求書単位の完全一致率：{_pct(best['doc_exact'])}。")),
        ("", "coin", _usd(best), ("Cost per invoice", "1件あたりの費用"),
         (f"Median latency {best['p50_latency_s']:.1f}s. + = one model's price is not published.",
          f"レイテンシ中央値{best['p50_latency_s']:.1f}秒。＋は価格非公開のモデルを含む。")),
    ]
    tiles_html = "".join(
        f'<div class="tile {cls}"><div class="ic">{ICONS[icon]}</div><div><div class="big">{html.escape(big)}</div>'
        f'{_t(*label, tag="div", cls="lbl")}{_t(*sub, tag="div", cls="sub")}</div></div>'
        for cls, icon, big, label, sub in tiles)
    return f"""
<section class="card chosen-card">
  <div class="chosen-head">
    <div>{_t("Production pipeline", "本番パイプライン", tag="div", cls="eyebrow")}<h2>{html.escape(title)}</h2>{_t(how_en, how_ja, tag="p", cls="muted")}</div>
    <div class="flow"><span>{_t("2 models extract", "2モデルが抽出")}</span>{ICONS["arrow"]}<span>{_t("Agreement?", "一致？")}</span>{ICONS["arrow"]}
      <span>{_t("Tie-breaker model", "判定モデル")}</span>{ICONS["arrow"]}<span>{_t("Rule-based validation", "ルール検証")}</span></div>
  </div>
  <div class="tiles">{tiles_html}</div>
  {_t(f"Positive class = auto-register. All metrics pooled over {m['n']} test cases.",
      f"陽性クラス＝自動登録。全指標は{m['n']}ケースの合計。", tag="p", cls="muted foot")}
</section>"""


def _confusion_matrix(m: dict) -> str:
    rows = []
    for actual, a_en, a_ja in CLASSES:
        row_total = sum(m["confusion"][(actual, p)] for p, *_ in CLASSES)
        cells = []
        for pred, p_en, _ in CLASSES:
            count = m["confusion"][(actual, pred)]
            share = count / row_total if row_total else 0
            kind = ("tp" if actual == pred else
                    "fp" if pred == "auto_register" else
                    "fn" if actual == "auto_register" else "err")
            label = {"tp": "correct", "fp": "FALSE POSITIVE: wrong data registered",
                     "fn": "false negative: safe, a person reviews it", "err": "misclassified, routed to a person"}[kind]
            tip = f"Actual: {a_en}\nPredicted: {p_en}\n{count} case{'s' if count != 1 else ''} ({_pct(share)} of row) · {label}"
            strength = 0 if not count else round(14 + 76 * share)
            cls = f"cm-cell {kind}" + (" on" if strength >= 55 else "") + (" alert" if kind == "fp" and count else "")
            cells.append(f'<div class="{cls}" style="--s:{strength}%" tabindex="0" data-tip="{html.escape(tip)}">'
                         f'<b>{count}</b><small>{_pct(share) if row_total else ""}</small></div>')
        rows.append(f'<div class="cm-rowhead">{_t(a_en, a_ja)}<small>n={row_total}</small></div>{"".join(cells)}')
    heads = "".join(f'<div class="cm-colhead">{_t(en, ja)}</div>' for _, en, ja in CLASSES)
    return (f'<div class="cm"><div class="cm-corner">{_t("Actual ↓  Predicted →", "正解 ↓　予測 →")}</div>{heads}'
            + "".join(rows) + "</div>")


def _metric_list(m: dict) -> str:
    items = [
        ("Accuracy", "正解率", _pct(m["accuracy"]), "Share of test cases with the right class.", "正しいクラスに分類された割合。"),
        ("Precision", "適合率", _pct(m["precision"]), "TP / (TP + FP) for auto-register.", "自動登録の TP /（TP + FP）。"),
        ("Recall", "再現率", _pct(m["recall"]), "TP / (TP + FN) for auto-register.", "自動登録の TP /（TP + FN）。"),
        ("False positives", "偽陽性", str(m["fp"]), "Wrongly auto-registered. Must be 0.", "誤って自動登録。0であるべき。"),
        ("False negatives", "偽陰性", str(m["fn"]), "Sent to a person although safe. Costs time, not money.",
         "安全なのに人へ回したもの。時間のコストのみ。"),
    ]
    return '<dl class="mlist">' + "".join(
        f'<div{" class=bad" if label == "False positives" and m["fp"] else ""}><dt>{_t(label, ja)}'
        f'{_t(d_en, d_ja, tag="small")}</dt><dd>{html.escape(val)}</dd></div>'
        for label, ja, val, d_en, d_ja in items) + "</dl>"


def _confusion_section(overall, by_variant, variants) -> str:
    views = [("all", "All conditions", "全条件", overall)] + [(k, en, ja, by_variant[k]) for k, en, ja, *_ in variants]
    tabs = "".join(f'<button role="tab" data-view="{k}" aria-selected="{"true" if i == 0 else "false"}">'
                   f'{_t(en, ja)} <span class="n">n={m["n"]}</span></button>' for i, (k, en, ja, m) in enumerate(views))
    panes = "".join(f'<div class="view" data-view="{k}" role="tabpanel"{"" if i == 0 else " hidden"}>'
                    f'<div class="cm-wrap">{_confusion_matrix(m)}{_metric_list(m)}</div></div>'
                    for i, (k, *_, m) in enumerate(views))
    return f"""
<section class="card">
  {_t("Confusion matrix", "混同行列", tag="h2")}
  {_t("Rows are the ground-truth class, columns are the pipeline's prediction. The diagonal is correct. "
      "The danger zone is the first column below the diagonal: a false positive would write wrong data to accounting.",
      "行が正解クラス、列が予測。対角線が正解。危険なのは1列目の対角線より下（偽陽性＝誤ったデータの登録）。", tag="p", cls="muted")}
  <div class="tabs" role="tablist" data-group="cm">{tabs}</div>
  <div data-group="cm">{panes}</div>
</section>"""


def _robustness_section(best, by_variant, variants) -> str:
    charts = [
        ("Decision accuracy", "判断の正解率", lambda v: by_variant[v]["accuracy"], 0),
        ("Auto-register recall", "自動登録の再現率", lambda v: by_variant[v]["recall"], 0),
        ("Field-level accuracy", "項目単位の正解率", lambda v: best["by_variant"][v]["field_accuracy"], 1),
    ]
    figs = []
    for en, ja, get, digits in charts:
        rows = "".join(
            f'<div class="brow" data-tip="{html.escape(f"{v_en}: {_pct(get(k), digits)}")}">{_t(v_en, v_ja, cls="bl")}'
            f'<div class="track"><i style="width:{(get(k) or 0) * 100:.1f}%"></i></div><b class="bv">{_pct(get(k), digits)}</b></div>'
            for k, v_en, v_ja, *_ in variants)
        figs.append(f'<figure class="mini">{_t(en, ja, tag="figcaption")}{rows}</figure>')
    low = by_variant.get("lowres")
    note = ""
    if low and low["fn"]:
        note = (f'<div class="note">{ICONS["info"]}' + _t(
            f"On low-resolution input, recall drops to {_pct(low['recall'])} by design: the low-resolution guard sends "
            f"scans under the DPI threshold to a person, so there are {low['fp']} false positives. "
            "Field-level accuracy stays high, but agreement between models is no longer trusted at that resolution.",
            f"低解像度では再現率が{_pct(low['recall'])}に下がりますが、これは設計どおりです。DPIしきい値未満のスキャンは人に回すため、"
            f"偽陽性は{low['fp']}件です。項目の正解率は高いものの、この解像度ではモデル間の一致を信頼しません。") + "</div>")
    return f"""
<section class="card">
  {_t("Robustness to input degradation", "入力劣化への頑健性", tag="h2")}
  {_t("The same invoices under three input conditions (data augmentation). Scale 0–100%.",
      "同じ請求書を3つの入力条件で評価（データ拡張）。目盛りは0〜100%。", tag="p", cls="muted")}
  <div class="minis">{"".join(figs)}</div>
  {note}
</section>"""


def _comparison_section(summary, chosen, metrics_of) -> str:
    metrics = [  # key, label en/ja, note en/ja, lower is better
        ("fields", "Field-level accuracy", "項目単位の正解率",
         "Share of all fields read exactly right. Higher is better.", "正しく読めた項目の割合。高いほど良い。", False),
        ("exact", "Exact match", "完全一致率",
         "Share of invoices with every field right. Higher is better.", "全項目が正しかった請求書の割合。高いほど良い。", False),
        ("accuracy", "Decision accuracy", "判断の正解率",
         "3-class accuracy over all conditions. Higher is better.", "全条件での3クラス分類の正解率。高いほど良い。", False),
        ("recall", "Recall (auto-register)", "再現率（自動登録）",
         "How much work is automated safely. Higher is better.", "安全に自動化できた割合。高いほど良い。", False),
        ("cost", "Cost / invoice", "費用／件",
         "AI cost per invoice. Lower is better. + = one model's price is not published.",
         "1件あたりのAI費用。低いほど良い。＋は価格非公開のモデルを含む。", True),
        ("latency", "Latency (p50)", "レイテンシ（中央値）",
         "Median time for the AI to answer one invoice. Lower is better.", "1件の応答時間の中央値。低いほど良い。", True),
    ]

    def value(r: dict, key: str) -> float | None:
        if key == "cost":
            return r["usd_per_invoice"] if (r["usd_complete"] or r["usd_per_invoice"]) else None
        return {"fields": r["field_accuracy"], "exact": r["doc_exact"], "accuracy": r["decision_accuracy"],
                "recall": metrics_of[r["system"]]["recall"], "latency": r["p50_latency_s"]}[key]

    def label(r: dict, key: str) -> str:
        if key == "cost":
            return _usd(r) if value(r, key) is not None else _t("price not published", "価格非公開")
        if key == "latency":
            return f'{r["p50_latency_s"]:.1f}s'
        return _pct(value(r, key), 1 if key == "fields" else 0)

    tabs, views = [], []
    for i, (key, en, ja, n_en, n_ja, lower) in enumerate(metrics):
        known = [value(r, key) for r in summary if value(r, key) is not None]
        top = 1.0 if key not in ("cost", "latency") else (max(known) or 1.0)
        ordered = sorted(summary, key=lambda r: (value(r, key) is None, (value(r, key) or 0) * (1 if lower else -1)))
        rows, last, rank = [], None, 0
        for pos, r in enumerate(ordered, 1):
            t, how_e, how_j = describe(r["system"])
            shown = label(r, key)
            if shown != last:  # ties share a rank
                rank, last = pos, shown
            val = value(r, key)
            m = metrics_of[r["system"]]
            tip = (f"{t}\nField acc. {_pct(r['field_accuracy'], 1)} · exact match {_pct(r['doc_exact'])}\n"
                   f"Accuracy {_pct(r['decision_accuracy'])} · precision {_pct(m['precision'])} · recall {_pct(m['recall'])}\n"
                   f"Cost {_usd(r)} · p50 {r['p50_latency_s']:.1f}s")
            is_best = r["system"] == chosen
            rows.append(
                f'<div class="srow{" chosen" if is_best else ""}" data-tip="{html.escape(tip)}">'
                f'<span class="rank">{rank}</span><div class="sname"><b>{html.escape(t)}</b>'
                + (f'<span class="badge">{_t("Production", "本番")}</span>' if is_best else "")
                + f'{_t(how_e, how_j, tag="small")}</div>'
                f'<div class="strack"><i style="width:{0 if val is None else max(1.5, val / top * 100):.1f}%"></i></div>'
                f'<b class="sval">{shown}</b></div>')
        tabs.append(f'<button role="tab" data-view="{key}" aria-selected="{"true" if i == 0 else "false"}">{_t(en, ja)}</button>')
        views.append(f'<div class="view" data-view="{key}" role="tabpanel"{"" if i == 0 else " hidden"}>'
                     f'{_t(n_en, n_ja, tag="p", cls="vnote")}{"".join(rows)}</div>')

    fps = [m["fp"] for m in metrics_of.values()]
    banner = ""
    if not any(fps):
        banner = (f'<div class="safe">{ICONS["shield"]}<div>'
                  + _t(f"Precision = 100% for all {len(summary)} pipelines (0 false positives).",
                       f"{len(summary)}パイプラインすべてで適合率100%（偽陽性0件）。", tag="b")
                  + _t("Rule-based validation catches every bad reading, whatever the model. "
                       "The pipelines differ in extraction quality, recall, cost and latency.",
                       "どのモデルでも、ルール検証が誤読をすべて止めました。違いは抽出品質・再現率・費用・速度です。", tag="span")
                  + "</div></div>")
    return f"""
<section class="card">
  {_t("Pipeline comparison", "パイプライン比較", tag="h2")}
  {_t("Pick a metric. Best is at the top; ties share a rank. The production pipeline is highlighted.",
      "指標を選んでください。上ほど良い結果（同点は同順位）。本番パイプラインは色付き。", tag="p", cls="muted")}
  {banner}
  <div class="tabs" role="tablist" data-group="cmp">{"".join(tabs)}</div>
  <div data-group="cmp">{"".join(views)}</div>
  {_full_table(summary, chosen, metrics_of)}
</section>"""


def _full_table(summary, chosen, metrics_of) -> str:
    rows = []
    for r in summary:
        t, en, ja = describe(r["system"])
        m = metrics_of[r["system"]]
        hw = r.get("handwriting_recall")
        rows.append(
            f'<tr class="{"chosen" if r["system"] == chosen else ""}"><td><div class="sys"><b>{html.escape(t)}</b>'
            + (f'<span class="badge">{_t("Production", "本番")}</span>' if r["system"] == chosen else "")
            + f'</div>{_t(en, ja, tag="small")}</td>'
            f'<td class="n">{_pct(m["precision"])}</td><td class="n">{_pct(m["recall"])}</td>'
            f'<td class="n">{_pct(r["decision_accuracy"])}</td><td class="n">{_pct(r["field_accuracy"], 1)}</td>'
            f'<td class="n">{_pct(r["doc_exact"])}</td><td class="n">{_pct(hw) if hw is not None else "–"}</td>'
            f'<td class="n">{_usd(r)}</td><td class="n">{r["calls_per_invoice"]:.2f}</td><td class="n">{r["p50_latency_s"]:.1f}s</td></tr>')
    heads = [("Pipeline", "パイプライン", ""), ("Precision", "適合率", "n"), ("Recall", "再現率", "n"),
             ("Accuracy", "正解率", "n"), ("Field acc.", "項目正解率", "n"), ("Exact match", "完全一致", "n"),
             ("Handwriting recall", "手書き検出", "n"), ("Cost / inv.", "費用/件", "n"), ("Calls / inv.", "呼出/件", "n"),
             ("p50", "中央値", "n")]
    return (f'<details class="more"><summary>{_t("Show all metrics as a table", "全指標を表で見る")}</summary>'
            '<div class="tablewrap"><table><thead><tr>'
            + "".join(f'<th class="{c}">{_t(en, ja)}</th>' for en, ja, c in heads)
            + f'</tr></thead><tbody>{"".join(rows)}</tbody></table></div>'
            + _t("+ = one model's price is not published, so only the other calls are counted. n/a = no published price. "
                 "Calls / inv. = average model calls per invoice (a cascade calls the tie-breaker only on disagreement).",
                 "+＝価格非公開のモデルがあり他の呼び出し分のみ計上。n/a＝価格非公開。呼出/件＝1件あたりの平均モデル呼び出し回数"
                 "（カスケードは不一致のときだけ判定モデルを呼ぶ）。", tag="p", cls="muted foot")
            + "</details>")


def _error_analysis(per_doc, chosen, variants) -> str:
    names = {k: (en, ja) for k, en, ja, *_ in variants}
    rows = []
    for k, *_ in variants:
        for d in _cases(per_doc, chosen, k):
            wrong = d.get("wrong_fields") or []
            if d["decision_ok"] and not wrong:
                continue
            if d.get("unsafe_auto"):
                kind, cls = ("False positive", "偽陽性"), "bad"
            elif not d["decision_ok"] and d["expected"] == "auto_register":
                kind, cls = ("False negative", "偽陰性"), "warn"
            elif not d["decision_ok"]:
                kind, cls = ("Misclassified", "誤分類"), "warn"
            else:
                kind, cls = ("Extraction error only", "抽出誤りのみ"), "info"
            caught = [ISSUE_NAMES.get(c, c.replace("_", " ").lower()) for c in dict.fromkeys(d.get("issues") or [])]
            rows.append(
                f'<tr><td><b>{html.escape(d["file"])}</b></td><td>{_t(*names[k])}</td>'
                f'<td>{html.escape(CLASS_NAME.get(d["expected"], d["expected"]))}</td>'
                f'<td>{html.escape(CLASS_NAME.get(d["decision"], d["decision"]))}</td>'
                f'<td><span class="tag {cls}">{_t(*kind)}</span></td>'
                f'<td class="n">{d["extraction"]["correct"]}/{d["extraction"]["total"]}</td>'
                f'<td class="small">{html.escape(", ".join(wrong[:4]) + (" …" if len(wrong) > 4 else "")) or "–"}</td>'
                f'<td class="small">{html.escape(", ".join(caught[:3])) or "–"}</td></tr>')
    if not rows:
        return ""
    heads = [("Sample", "サンプル"), ("Condition", "条件"), ("Ground truth", "正解"), ("Prediction", "予測"),
             ("Error type", "誤りの種類"), ("Fields", "項目"), ("Misread fields", "誤読した項目"), ("Caught by", "検出したチェック")]
    return f"""
<section class="card">
  {_t("Error analysis", "エラー分析", tag="h2")}
  {_t(f"Every test case of the production pipeline with a wrong class or a misread field ({len(rows)} of "
      f"{len(_cases(per_doc, chosen))}). 'Caught by' is the validation rule that routed it to a person.",
      f"本番パイプラインで、クラスの誤りまたは項目の誤読があった全ケース（{len(_cases(per_doc, chosen))}件中{len(rows)}件）。"
      "「検出したチェック」は人に回したルール。", tag="p", cls="muted")}
  <div class="tablewrap"><table class="errors"><thead><tr>{"".join(f"<th>{_t(en, ja)}</th>" for en, ja in heads)}</tr></thead>
  <tbody>{"".join(rows)}</tbody></table></div>
</section>"""


def _methodology(variants) -> str:
    terms = [
        ("Test set", "テストセット", "The 12 sample invoices, each labelled by hand (ground truth) and checked with arithmetic tests "
         "(lines add up to totals, tax is right).", "12件のサンプル請求書。手作業で正解ラベルを付け、計算テスト（明細合計・税額）で確認。"),
        ("Input conditions", "入力条件", "; ".join(f"{en}: {d}" for _, en, _, d, _ in variants),
         "；".join(f"{ja}：{d}" for _, _, ja, _, d in variants)),
        ("Classes", "クラス", "Auto-register, human review, duplicate. Positive class = auto-register.",
         "自動登録・人の確認・重複。陽性クラス＝自動登録。"),
        ("Precision / recall", "適合率／再現率", "For the positive class. A false positive is any auto-registration that "
         "should have gone to a person or carried wrong data.", "陽性クラスについて計算。人に回すべきもの、または誤ったデータでの自動登録はすべて偽陽性。"),
        ("Field-level accuracy", "項目単位の正解率", "Correct fields / all fields (header fields, line count, and 6 fields per "
         "line item), micro-averaged within a condition, then averaged over conditions.",
         "正しい項目数／全項目数（ヘッダー、明細数、明細ごとの6項目）。条件内でマイクロ平均し、条件間で平均。"),
        ("Exact match", "完全一致", "An invoice counts only if every field is right.", "全項目が正しい請求書のみを数える。"),
        ("Inference", "推論", "Temperature 0, one run per test case; model answers are cached so scoring is reproducible "
         "(make bench-score). With n = 36 per pipeline, small differences are not significant.",
         "temperature 0、各ケース1回。回答はキャッシュされ再採点可能（make bench-score）。n＝36のため小さな差は有意ではない。"),
    ]
    items = "".join(f'<div><dt>{_t(en, ja)}</dt><dd>{_t(d_en, d_ja)}</dd></div>' for en, ja, d_en, d_ja in terms)
    return f"""
<section class="card how">
  {_t("Methodology", "評価方法", tag="h2")}
  <dl class="glossary">{items}</dl>
</section>"""


ICONS = {k: f'<svg viewBox="0 0 24 24" width="18" height="18" fill="none" stroke="currentColor" stroke-width="2" '
            f'stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">{v}</svg>' for k, v in {
    "shield": '<path d="M12 22s8-4 8-10V5l-8-3-8 3v7c0 6 8 10 8 10z"/><path d="m9 12 2 2 4-4"/>',
    "target": '<circle cx="12" cy="12" r="10"/><circle cx="12" cy="12" r="6"/><circle cx="12" cy="12" r="2"/>',
    "check": '<path d="M20 6 9 17l-5-5"/>',
    "x": '<path d="M18 6 6 18M6 6l12 12"/>',
    "coin": '<circle cx="12" cy="12" r="10"/><path d="M16 8h-6a2 2 0 1 0 0 4h4a2 2 0 1 1 0 4H8M12 18V6"/>',
    "person": '<circle cx="12" cy="8" r="4"/><path d="M4 21a8 8 0 0 1 16 0"/>',
    "info": '<circle cx="12" cy="12" r="10"/><path d="M12 16v-4M12 8h.01"/>',
    "tray": '<path d="M22 12h-6l-2 3h-4l-2-3H2"/><path d="M5.45 5.11 2 12v6a2 2 0 0 0 2 2h16a2 2 0 0 0 2-2v-6l-3.45-6.89A2 2 0 0 0 16.76 4H7.24a2 2 0 0 0-1.79 1.11z"/>',
    "copy": '<rect x="9" y="9" width="13" height="13" rx="2"/><path d="M5 15H4a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h9a2 2 0 0 1 2 2v1"/>',
    "arrow": '<path d="M5 12h14M13 6l6 6-6 6"/>',
    "back": '<path d="m15 18-6-6 6-6"/>',
    "moon": '<path d="M21 12.8A9 9 0 1 1 11.2 3a7 7 0 0 0 9.8 9.8z"/>',
}.items()}


def _page(back_href: str, body: str) -> str:
    return f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>Benchmark · Invoice Intake</title>
<link rel="icon" href="data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 32 32'%3E%3Crect width='32' height='32' rx='8' fill='%234f46e5'/%3E%3Ctext x='16' y='22' font-size='17' text-anchor='middle' fill='white'%3E%E8%AB%8B%3C/text%3E%3C/svg%3E">
<script>(function(){{var s=localStorage.getItem("theme");document.documentElement.dataset.theme=s||(matchMedia("(prefers-color-scheme: dark)").matches?"dark":"light");}})();</script>
<style>{CSS}</style></head><body>
<header class="topbar"><div class="in">
  <a class="brand" href="{html.escape(back_href)}"><div class="logo">請</div><div>{_t("Invoice Intake", "請求書取り込み", tag="b")}{_t("AI reads · checks catch mistakes · people decide", "AIが読み取り・チェックでミスを防ぎ・人が判断", tag="small")}</div></a>
  <div class="spacer"></div>
  <a class="back" href="{html.escape(back_href)}">{ICONS["back"]}{_t("Back to inbox", "受信トレイへ戻る")}</a>
  <div class="seg"><button data-lang="en">EN</button><button data-lang="ja">日本語</button></div>
  <button class="iconbtn" id="theme" aria-label="Light / dark">{ICONS["moon"]}</button>
</div></header>
<main>{body}</main>
<div id="tip" role="tooltip"></div>
<script>{JS}</script>
</body></html>"""


CSS = """
:root{--bg:#f5f6fa;--surface:#fff;--surface-2:#fafbfd;--border:#e6e8ef;--text:#111827;--muted:#6b7280;--faint:#9ca3af;
--primary:#4f46e5;--primary-2:#7c3aed;--primary-soft:#eef2ff;--primary-text:#4338ca;--track:#eef0f5;
--ok:#047857;--ok-soft:#ecfdf5;--warn:#b45309;--warn-soft:#fffbeb;--bad:#dc2626;--bad-soft:#fef2f2;
--shadow:0 1px 2px rgba(16,24,40,.04),0 4px 16px rgba(16,24,40,.05);color-scheme:light;
--f-ok:#047857;--f-warn:#ca8a04;--f-bad:#dc2626;--on-f:#fff;--bar:#c3c8d4}
[data-theme=dark]{--bg:#0b1020;--surface:#121a2b;--surface-2:#0f1626;--border:#24304a;--text:#e5e7eb;--muted:#94a3b8;--faint:#64748b;
--primary:#818cf8;--primary-2:#a78bfa;--primary-soft:#1e2350;--primary-text:#c7d2fe;--track:#1c2640;
--ok:#34d399;--ok-soft:#06261d;--warn:#fbbf24;--warn-soft:#2a1f05;--bad:#f87171;--bad-soft:#2c0f12;--shadow:none;color-scheme:dark;
--f-ok:#10b981;--f-warn:#c29409;--f-bad:#f0506e;--on-f:#0b1020;--bar:#3a4664}
*{box-sizing:border-box}html,body{margin:0}
body{font:14px/1.55 -apple-system,BlinkMacSystemFont,"Segoe UI","Hiragino Sans","Noto Sans JP","Yu Gothic UI",sans-serif;
background:var(--bg);color:var(--text);-webkit-font-smoothing:antialiased}
a{color:var(--primary-text)}
.topbar{position:sticky;top:0;z-index:5;background:color-mix(in srgb,var(--surface) 88%,transparent);backdrop-filter:blur(10px);border-bottom:1px solid var(--border)}
.topbar .in{max-width:1180px;margin:0 auto;padding:10px 24px;display:flex;align-items:center;gap:12px}
.brand{display:flex;gap:10px;align-items:center;color:inherit;text-decoration:none}.brand b{display:block;font-size:15px}
.brand small{color:var(--muted);font-size:12px}.logo{width:36px;height:36px;border-radius:10px;display:grid;place-items:center;color:#fff;
font-weight:700;font-size:18px;background:linear-gradient(135deg,var(--primary),var(--primary-2))}
.spacer{flex:1}.back{display:flex;align-items:center;gap:4px;text-decoration:none;font-weight:500;padding:6px 10px;border-radius:8px}
.back:hover{background:var(--primary-soft)}
.seg{display:flex;border:1px solid var(--border);border-radius:8px;overflow:hidden}.seg button{border:0;background:none;color:var(--muted);
padding:5px 10px;font:inherit;font-size:12px;cursor:pointer}.seg button.on{background:var(--primary-soft);color:var(--primary-text);font-weight:600}
.iconbtn{border:0;background:none;color:var(--muted);cursor:pointer;padding:6px;border-radius:8px}.iconbtn:hover{background:var(--primary-soft)}
main{max-width:1180px;margin:0 auto;padding:28px 24px 60px;display:grid;gap:20px}main>*{min-width:0}
.hero h1{font-size:30px;line-height:1.2;margin:4px 0 8px;letter-spacing:-.01em}.hero p{color:var(--muted);margin:0;max-width:760px;font-size:15px}
.eyebrow{font-size:12px;font-weight:600;text-transform:uppercase;letter-spacing:.06em;color:var(--primary-text)}
.card{background:var(--surface);border:1px solid var(--border);border-radius:16px;padding:22px 24px;box-shadow:var(--shadow)}
.card h2{font-size:18px;margin:0 0 4px}.muted{color:var(--muted)}.card>p.muted{margin:0 0 16px}
.chosen-card{background:linear-gradient(180deg,var(--primary-soft),var(--surface) 60%)}
.chosen-head{display:flex;justify-content:space-between;gap:20px;flex-wrap:wrap;align-items:flex-start;margin-bottom:18px}
.chosen-head h2{font-size:22px;margin:4px 0 2px}.chosen-head p{margin:0}
.flow{display:flex;align-items:center;gap:6px;flex-wrap:wrap;color:var(--muted);font-size:12px}
.flow span{background:var(--surface);border:1px solid var(--border);border-radius:999px;padding:4px 10px;color:var(--text)}
.tiles{display:grid;grid-template-columns:repeat(4,1fr);gap:14px}
.tile{display:flex;gap:12px;background:var(--surface);border:1px solid var(--border);border-radius:14px;padding:16px}
.tile .ic{width:38px;height:38px;flex:none;border-radius:10px;display:grid;place-items:center;background:var(--primary-soft);color:var(--primary-text)}
.tile.ok .ic{background:var(--ok-soft);color:var(--ok)}.tile .big{font-size:28px;font-weight:700;line-height:1.1;font-variant-numeric:tabular-nums}
.tile .lbl{font-weight:600;margin-top:2px}.tile .sub{color:var(--muted);font-size:12px;margin-top:4px}
.note{display:flex;gap:10px;align-items:flex-start;margin-top:16px;padding:12px 14px;border-radius:12px;background:var(--surface-2);
border:1px solid var(--border);color:var(--muted)}.note svg{flex:none;margin-top:2px;color:var(--primary-text)}
.tablewrap{overflow-x:auto;border:1px solid var(--border);border-radius:12px}
table{border-collapse:collapse;width:100%;min-width:860px}th,td{padding:10px 10px;border-bottom:1px solid var(--border);text-align:left;vertical-align:middle}
tbody tr:last-child td{border-bottom:0}th{background:var(--surface-2);font-size:11px;text-transform:uppercase;letter-spacing:.05em;color:var(--muted);font-weight:600}
th.n,td.n{text-align:right;font-variant-numeric:tabular-nums}td.n{white-space:nowrap}th.c,td.c{text-align:center}
tr.chosen td{background:var(--primary-soft)}tbody tr:hover td{background:color-mix(in srgb,var(--primary-soft) 55%,transparent)}
.sys{display:flex;gap:6px 8px;align-items:center;flex-wrap:wrap}th:first-child,td:first-child{min-width:210px}td small{color:var(--muted);display:block}
.badge{font-size:11px;font-weight:600;color:#fff;background:var(--primary);padding:1px 8px;border-radius:999px;white-space:nowrap}
[data-theme=dark] .badge{color:#0b1020}
.pill{display:inline-flex;align-items:center;gap:4px;padding:2px 10px;border-radius:999px;font-weight:600;font-variant-numeric:tabular-nums}
.pill svg{width:14px;height:14px}.pill.ok{background:var(--ok-soft);color:var(--ok)}.pill.bad{background:var(--bad-soft);color:var(--bad)}
.cm-wrap{display:grid;grid-template-columns:minmax(0,1.3fr) minmax(240px,1fr);gap:28px;align-items:start}
.cm{display:grid;grid-template-columns:130px repeat(3,minmax(0,1fr));gap:6px}
.cm-corner{font-size:11px;color:var(--faint);align-self:end;padding-bottom:6px;white-space:pre}
.cm-colhead{font-size:12px;font-weight:600;color:var(--muted);text-align:center;align-self:end;padding-bottom:4px}
.cm-rowhead{font-size:13px;font-weight:600;display:flex;flex-direction:column;justify-content:center}
.cm-rowhead small{font-weight:400;color:var(--faint);font-size:11px}
.cm-cell{min-height:78px;border-radius:10px;display:flex;flex-direction:column;align-items:center;justify-content:center;gap:2px;
background:color-mix(in srgb,var(--primary) var(--s),var(--surface-2));border:1px solid var(--border);cursor:default;outline:none}
.cm-cell b{font-size:24px;line-height:1;font-variant-numeric:tabular-nums}.cm-cell small{font-size:11px;color:var(--muted)}
.cm-cell.on{color:#fff}.cm-cell.on small{color:rgba(255,255,255,.85)}[data-theme=dark] .cm-cell.on{color:#0b1020}
[data-theme=dark] .cm-cell.on small{color:rgba(11,16,32,.8)}
.cm-cell.alert{box-shadow:0 0 0 3px var(--bad)}.cm-cell:hover,.cm-cell:focus-visible{box-shadow:0 0 0 2px var(--surface),0 0 0 4px var(--text)}
.mlist{margin:0;display:grid;gap:2px}.mlist>div{display:flex;justify-content:space-between;gap:12px;padding:9px 0;border-bottom:1px solid var(--border)}
.mlist>div:last-child{border-bottom:0}.mlist dt{font-weight:600}.mlist dt small{display:block;font-weight:400;color:var(--muted);font-size:12px}
.mlist dd{margin:0;font-size:20px;font-weight:700;font-variant-numeric:tabular-nums;white-space:nowrap}.mlist .bad dd{color:var(--bad)}
.tabs .n{font-size:11px;opacity:.75;margin-left:2px}
.minis{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:28px}.mini{margin:0}
.mini figcaption{font-weight:600;margin-bottom:8px}
.brow{display:grid;grid-template-columns:118px 1fr 52px;align-items:center;gap:8px;padding:6px 0;cursor:default}
.brow .bl{color:var(--muted);font-size:13px}.brow .bv{text-align:right;font-variant-numeric:tabular-nums}
.track{height:14px;background:var(--track);border-radius:4px;overflow:hidden}
.track i{display:block;height:100%;background:var(--primary);border-radius:0 4px 4px 0}.brow:hover .track i{filter:brightness(1.12)}
.errors{min-width:980px}.errors td.small{font-size:12px;color:var(--muted)}
.tag{display:inline-block;padding:2px 9px;border-radius:999px;font-size:12px;font-weight:600;white-space:nowrap}
.tag.bad{background:var(--bad-soft);color:var(--bad)}.tag.warn{background:var(--warn-soft);color:var(--warn)}
.tag.info{background:var(--primary-soft);color:var(--primary-text)}
.glossary{margin:10px 0 0;display:grid;gap:0}.glossary>div{display:grid;grid-template-columns:200px 1fr;gap:16px;padding:10px 0;border-bottom:1px solid var(--border)}
.glossary>div:last-child{border-bottom:0}.glossary dt{font-weight:600}.glossary dd{margin:0;color:var(--muted)}
.safe{display:flex;gap:12px;align-items:center;padding:12px 14px;border-radius:12px;background:var(--ok-soft);color:var(--ok);margin:4px 0 16px}
.safe svg{flex:none;width:24px;height:24px}.safe b{display:block;color:var(--text)}.safe span{color:var(--muted);font-size:13px}
.tabs{display:flex;gap:6px;flex-wrap:wrap;margin:0 0 12px}
.tabs button{border:1px solid var(--border);background:var(--surface);color:var(--muted);padding:6px 14px;border-radius:999px;font:inherit;font-size:13px;cursor:pointer}
.tabs button:hover{color:var(--text);border-color:var(--primary)}
.tabs button[aria-selected=true]{background:var(--primary);border-color:var(--primary);color:#fff;font-weight:600}
[data-theme=dark] .tabs button[aria-selected=true]{color:#0b1020}
.vnote{color:var(--muted);font-size:13px;margin:0 0 8px}
.srow{display:grid;grid-template-columns:22px minmax(200px,320px) minmax(0,1fr) 110px;gap:14px;align-items:center;padding:8px 10px;border-radius:10px;cursor:default}
.srow:hover{background:var(--surface-2)}.srow.chosen{background:var(--primary-soft)}
.rank{color:var(--faint);font-size:12px;text-align:right;font-variant-numeric:tabular-nums}
.sname{display:flex;flex-wrap:wrap;align-items:center;gap:2px 8px}.sname small{flex-basis:100%;color:var(--muted);font-size:12px}
.strack{height:12px;background:var(--track);border-radius:4px;overflow:hidden}
.strack i{display:block;height:100%;background:var(--bar);border-radius:0 4px 4px 0}.srow.chosen .strack i{background:var(--primary)}
.srow:hover .strack i{filter:brightness(1.1)}.sval{text-align:right;font-variant-numeric:tabular-nums;font-weight:600}
.sval span{font-weight:400;color:var(--muted);font-size:12px}
details.more{margin-top:18px}details.more summary{cursor:pointer;color:var(--primary-text);font-weight:600;padding:4px 0;margin-bottom:10px}
.foot{font-size:12px;margin:10px 0 0}.empty{text-align:center;color:var(--muted);padding:48px}
#tip{position:fixed;pointer-events:none;z-index:10;background:var(--text);color:var(--bg);padding:6px 10px;border-radius:8px;font-size:12px;
max-width:340px;white-space:pre-line;opacity:0;transition:opacity .1s;box-shadow:0 4px 16px rgba(0,0,0,.2)}#tip.on{opacity:1}
@media (max-width:900px){.tiles{grid-template-columns:1fr 1fr}.brand small{display:none}.cm-wrap,.minis{grid-template-columns:1fr}}
@media (max-width:560px){.flow{display:none}.cm{grid-template-columns:92px repeat(3,minmax(0,1fr));gap:4px}.cm-cell{min-height:62px}.cm-cell b{font-size:19px}.glossary>div{grid-template-columns:1fr;gap:2px}.srow{grid-template-columns:18px minmax(0,1fr) auto;grid-template-areas:'r n v' 'r b b';gap:4px 10px}.rank{grid-area:r}.sname{grid-area:n}.strack{grid-area:b}.sval{grid-area:v}.tiles{grid-template-columns:1fr}.hero h1{font-size:24px}main{padding:20px 14px 40px}.back span{display:none}}
@media (forced-colors:active){.track i,.strack i{background:CanvasText}.cm-cell{border:1px solid CanvasText}}
"""

JS = """
(function(){
  var LANG=localStorage.getItem("lang")||((navigator.language||"").indexOf("ja")===0?"ja":"en");
  function apply(){
    document.documentElement.lang=LANG;
    document.querySelectorAll("[data-ja]").forEach(function(el){el.textContent=el.getAttribute("data-"+LANG);});
    document.querySelectorAll("[data-lang]").forEach(function(b){b.classList.toggle("on",b.getAttribute("data-lang")===LANG);});
  }
  document.querySelectorAll("[data-lang]").forEach(function(b){b.onclick=function(){LANG=b.getAttribute("data-lang");localStorage.setItem("lang",LANG);apply();};});
  document.getElementById("theme").onclick=function(){var d=document.documentElement;d.dataset.theme=d.dataset.theme==="dark"?"light":"dark";localStorage.setItem("theme",d.dataset.theme);};
  document.querySelectorAll(".tabs[data-group]").forEach(function(list){
    var g=list.getAttribute("data-group"),panes=document.querySelector("div[data-group='"+g+"']:not(.tabs)");
    list.querySelectorAll("[data-view]").forEach(function(b){b.onclick=function(){
      var k=b.getAttribute("data-view");
      list.querySelectorAll("[data-view]").forEach(function(x){x.setAttribute("aria-selected",x===b?"true":"false");});
      panes.querySelectorAll(":scope>.view").forEach(function(v){v.hidden=v.getAttribute("data-view")!==k;});
    };});
  });
  var tip=document.getElementById("tip");
  function show(t,x,y){tip.textContent=t.getAttribute("data-tip");tip.classList.add("on");
    x=Math.min(x+14,innerWidth-tip.offsetWidth-8);var yy=y+16;if(yy+tip.offsetHeight>innerHeight-8)yy=y-tip.offsetHeight-12;
    tip.style.left=Math.max(8,x)+"px";tip.style.top=yy+"px";}
  document.addEventListener("focusin",function(e){var t=e.target.closest&&e.target.closest("[data-tip]");
    if(!t){tip.classList.remove("on");return;}var r=t.getBoundingClientRect();show(t,r.left,r.bottom-8);});
  document.addEventListener("click",function(e){var t=e.target.closest&&e.target.closest("[data-tip]");if(t)show(t,e.clientX,e.clientY);});
  document.addEventListener("mousemove",function(e){
    var t=e.target.closest&&e.target.closest("[data-tip]");
    if(!t){tip.classList.remove("on");return;}
    show(t,e.clientX,e.clientY);
  });
  apply();
})();
"""
