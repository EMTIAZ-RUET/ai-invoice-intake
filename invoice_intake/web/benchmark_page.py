"""The benchmark page: how well each AI setup read the 12 sample invoices.

One function, `render()`, used by the app (`GET /benchmark`) and by the Cloudflare build
(scripts/build_cloudflare.py), so both show the same page. Pure HTML + a little inline JS (theme, language, tooltips); no external files.
"""

from __future__ import annotations

import html
import json
import re
from pathlib import Path

RESULTS = Path(__file__).resolve().parents[2] / "benchmark" / "results"
DEFAULT_SYSTEM = "cascade:deepseek-v4.1-flash+glm-5.3-flash>minimax-m3"

MODEL_NAMES = {"deepseek-v4.1-flash": "DeepSeek V4.1 Flash", "glm-5.3-flash": "GLM 5.3 Flash", "minimax-m3": "MiniMax M3"}
VARIANTS = [  # key, English, Japanese, plain explanation (en, ja)
    ("clean", "Clean", "きれい", "The files as received.", "受け取ったままのファイル。"),
    ("skew", "Crooked", "傾き", "Turned a little and grainy, like a quick scan.", "少し傾いてざらついた、急いだスキャン。"),
    ("lowres", "Blurry", "ぼやけ", "Very low quality (about 70 dpi), like a cheap copier.", "安いコピー機のような低画質（約70dpi）。"),
]
DECISION_ICON = {"auto_register": "tray", "needs_review": "person", "duplicate": "copy"}
OUTCOME = {"auto_register": ("Registered", "登録"), "needs_review": ("To a person", "人が確認"),
           "duplicate": ("Stopped: duplicate", "重複で停止")}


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
    """(title, how it works in English, in Japanese)"""
    kind, _, rest = system.partition(":") if ":" in system else ("single", "", system)
    if kind == "cascade":
        pair, _, judge = rest.partition(">")
        a, b = pair.split("+")
        return f"{_name(a)} + {_name(b)}", f"Both read. If they disagree, {_name(judge)} decides.", \
            f"2つが読み、食い違うと{_name(judge)}が判定。"
    if kind == "pair":
        a, b = rest.split("+")
        return f"{_name(a)} + {_name(b)}", "Both read. Any disagreement goes to a person.", "2つが読み、食い違いは人が確認。"
    return _name(rest), "One model reads alone.", "1つのモデルだけで読む。"


def _t(en: str, ja: str, tag: str = "span", cls: str = "") -> str:
    c = f' class="{cls}"' if cls else ""
    return f'<{tag}{c} data-ja="{html.escape(ja)}" data-en="{html.escape(en)}">{html.escape(en)}</{tag}>'


def _pct(x: float, digits: int = 0) -> str:
    return f"{x * 100:.{digits}f}%"


def _usd(r: dict) -> str:
    if not r["usd_complete"] and not r["usd_per_invoice"]:
        return "n/a*"  # every call was to a model whose price is not published
    return f"${r['usd_per_invoice']:.4f}" + ("" if r["usd_complete"] else "+")


def render(chosen: str = DEFAULT_SYSTEM, summary: list[dict] | None = None, per_doc: list[dict] | None = None,
           back_href: str = "/") -> str:
    if summary is None or per_doc is None:
        summary, per_doc = load()
    if not summary:
        return _page(back_href, '<section class="card empty">' + _t(
            "No benchmark results yet. Run: make bench", "ベンチマーク結果がまだありません。実行: make bench", "p") + "</section>")
    best = next((r for r in summary if r["system"] == chosen), summary[0])
    chosen = best["system"]
    runs = {r["variant"]: r for r in per_doc if r["system"] == chosen and r.get("rep", 0) == 0}
    title, how_en, how_ja = describe(chosen)
    worst_unsafe = max(r["unsafe_auto_registrations"] for r in summary)
    n_docs = len(next(iter(runs.values()))["docs"]) if runs else 12

    # --- headline tiles ------------------------------------------------------------------------------
    clean_skew = [best["by_variant"][v]["decision_accuracy"] for v in ("clean", "skew") if v in best["by_variant"]]
    tiles = [
        ("ok", "shield", str(best["unsafe_auto_registrations"]),
         ("Wrong registrations", "誤登録"),
         ("Invoices put into accounting with wrong data. Must be 0." + (" It was 0 for every setup." if worst_unsafe == 0 else ""),
          "誤ったデータで登録された請求書。0であるべき数字。" + ("すべての構成で0でした。" if worst_unsafe == 0 else ""))),
        ("", "target", _pct(min(clean_skew), 0) if clean_skew else "-",
         ("Right decision", "正しい判断"),
         ("On clean and crooked scans: registered, sent to a person, or stopped, exactly as it should.",
          "きれい・傾いたスキャンで、登録・人へ回す・停止を正しく判断。")),
        ("", "check", _pct(best["field_accuracy"], 1),
         ("Fields read correctly", "項目の正解率"),
         ("Supplier, numbers, dates, every line and amount, over all tests.", "取引先・番号・日付・明細・金額（全テスト）。")),
        ("", "coin", _usd(best),
         ("AI cost per invoice", "1件あたりのAI費用"),
         ("About ¥0.3. One model's price is not published, so the real cost is a little higher.",
          "約0.3円。1つのモデルは価格非公開のため、実際は少し高めです。")),
    ]
    tiles_html = "".join(
        f'<div class="tile {cls}"><div class="ic">{ICONS[icon]}</div><div><div class="big">{html.escape(big)}</div>'
        f'{_t(*label, tag="div", cls="lbl")}{_t(*sub, tag="div", cls="sub")}</div></div>'
        for cls, icon, big, label, sub in tiles)

    # --- every test as one square: rows = scan quality, columns = invoices -----------------------------
    files = [d["file"] for d in next(iter(runs.values()))["docs"]] if runs else []
    verdicts = {"ok": ("Right", "正しい"), "warn": ("Sent to a person to be safe", "安全のため人へ"),
                "bad": ("Wrong registration", "誤登録")}
    total = {"ok": 0, "warn": 0, "bad": 0}
    expected_of: dict[str, str] = {}
    mrows = []
    for v, en, ja, d_en, d_ja in VARIANTS:
        if v not in runs:
            continue
        docs = {d["file"]: d for d in runs[v]["docs"]}
        counts = {"ok": 0, "warn": 0, "bad": 0}
        cells = []
        for f in files:
            d = docs.get(f)
            if d is None:
                cells.append('<span class="cell none"></span>')
                continue
            expected_of[f] = d["expected"]
            state = "ok" if d["decision_ok"] else ("bad" if d.get("unsafe_auto") else "warn")
            counts[state] += 1
            ex = d["extraction"]
            wrong = ", ".join(d.get("wrong_fields") or [])
            tip = (f"{f} · {en.lower()} scan\n{verdicts[state][0]}: {OUTCOME.get(d['decision'], (d['decision'],))[0]}"
                   f" (should be: {OUTCOME.get(d['expected'], (d['expected'],))[0]})\n"
                   f"Fields read right: {ex['correct']} of {ex['total']}" + (f"\nMisread: {wrong}" if wrong else ""))
            cells.append(f'<span class="cell {state}" tabindex="0" data-tip="{html.escape(tip)}" aria-label="{html.escape(tip)}">'
                         f'{ICONS[DECISION_ICON.get(d["decision"], "info")]}</span>')
        for k in total:
            total[k] += counts[k]
        n = sum(counts.values())
        fields = _pct(best["by_variant"][v]["field_accuracy"], 1)
        stat = (_t(f"{counts['ok']} of {n} right", f"{n}件中{counts['ok']}件正しい", tag="b")
                + (_t(f"{counts['warn']} to a person to be safe", f"{counts['warn']}件は安全のため人へ", tag="span", cls="w")
                   if counts["warn"] else "")
                + (_t(f"{counts['bad']} wrong", f"{counts['bad']}件誤り", tag="span", cls="b") if counts["bad"] else "")
                + _t(f"Fields read right: {fields}", f"項目の正解率：{fields}", tag="small"))
        mrows.append(f'<div class="mlabel">{_t(en, ja, tag="b")}{_t(d_en, d_ja, tag="small")}</div>'
                     f'<div class="cells">{"".join(cells)}</div><div class="mstat">{stat}</div>')

    def short(f: str) -> str:
        m = re.search(r"\d+", f)
        return m.group(0) if m else f[:4]

    head = "".join(f'<span class="col" data-tip="{html.escape(f)}">{html.escape(short(f))}</span>' for f in files)
    should = "".join(
        f'<span class="cell expect" tabindex="0" data-tip="{html.escape(f + chr(10) + "Should be: " + OUTCOME.get(expected_of.get(f, ""), ("?",))[0])}">'
        f'{ICONS[DECISION_ICON.get(expected_of.get(f, ""), "info")]}</span>' for f in files)
    matrix_html = (
        f'<div class="matrix" style="--n:{len(files)}">'
        f'<div class="mlabel head">{_t("Invoice", "請求書", tag="small")}</div><div class="cells cols">{head}</div><div></div>'
        + "".join(mrows)
        + f'<div class="mlabel">{_t("Should be", "正解", tag="b")}{_t("What a careful person would do", "注意深い担当者の判断", tag="small")}</div>'
        f'<div class="cells">{should}</div><div class="mstat">'
        + _t("The right answer for each invoice", "各請求書の正しい扱い", tag="small") + "</div></div>")

    tests = sum(total.values())
    stack = "".join(f'<i class="{k}" style="flex:{total[k]}" data-tip="{total[k]} · {verdicts[k][0]}"></i>' for k in total if total[k])
    stack_legend = "".join(
        f'<div class="sl {k}"><span class="sw {k}">{ICONS[{"ok": "check", "warn": "person", "bad": "x"}[k]]}</span>'
        f'<b>{total[k]}</b>{_t(*verdicts[k])}</div>' for k in total)
    key_html = (
        '<div class="key">'
        f'<span><span class="sw ok"></span>{_t("Right", "正しい")}</span>'
        f'<span><span class="sw warn"></span>{_t("Sent to a person to be safe", "安全のため人へ")}</span>'
        f'<span><span class="sw bad"></span>{_t("Wrong registration", "誤登録")}</span>'
        '<span class="sep"></span>'
        f'<span>{ICONS["tray"]}{_t("Registered", "登録")}</span>'
        f'<span>{ICONS["person"]}{_t("Sent to a person", "人が確認")}</span>'
        f'<span>{ICONS["copy"]}{_t("Stopped: duplicate", "重複で停止")}</span></div>')

    low = runs.get("lowres", {}).get("docs", [])
    low_extra = sum(1 for d in low if not d["decision_ok"] and d["decision"] == "needs_review")
    note_html = ""
    if low_extra:
        note_html = (f'<div class="note">{ICONS["info"]}' + _t(
            f"Amber squares are on purpose: when a scan is too blurry to trust ({low_extra} of {len(low)} blurry invoices), "
            "the system sends it to a person instead of guessing. Nothing wrong was registered.",
            f"黄色は意図的です。画質が悪く信頼できないとき（ぼやけ{len(low)}件中{low_extra}件）は、推測せず人に回します。誤登録はありません。")
            + "</div>")

    # --- all setups: one bar chart, pick what to compare ---------------------------------------------
    metrics = [  # key, label en/ja, note en/ja, lower is better
        ("decision", "Right decision", "正しい判断",
         "How often the setup made the right choice, over all 3 scan qualities. Blurry scans sent to a person to be safe count as not right here. Higher is better.",
         "3つの画質すべてでの正しい判断の割合。ぼやけで安全のため人へ回したものはここでは不正解扱い。高いほど良い。", False),
        ("fields", "Fields read right", "項目の正解率",
         "Share of all fields (supplier, numbers, dates, every line and amount) read exactly right. Higher is better.",
         "全項目（取引先・番号・日付・明細・金額）のうち正しく読めた割合。高いほど良い。", False),
        ("perfect", "Invoices read perfectly", "完全に読めた請求書",
         "Invoices where every single field was right. Higher is better.", "すべての項目が正しかった請求書の割合。高いほど良い。", False),
        ("cost", "Cost per invoice", "1件あたりの費用",
         "AI cost for one invoice. Lower is better. + means one model's price is not published, so the real cost is a little higher.",
         "1件あたりのAI費用。低いほど良い。＋は価格非公開のモデルがあり、実際は少し高めという意味。", True),
        ("speed", "Speed", "速さ", "Typical wait for the AI to answer one invoice. Shorter is better.",
         "1件のAI応答にかかる典型的な時間。短いほど良い。", True),
    ]

    def value(r: dict, key: str) -> float | None:
        if key == "cost":
            return r["usd_per_invoice"] if (r["usd_complete"] or r["usd_per_invoice"]) else None
        return {"decision": r["decision_accuracy"], "fields": r["field_accuracy"], "perfect": r["doc_exact"],
                "speed": r["p50_latency_s"]}[key]

    def label(r: dict, key: str) -> str:
        if key == "cost":
            return _usd(r) if value(r, key) is not None else _t("price not published", "価格非公開")
        if key == "speed":
            return f'{r["p50_latency_s"]:.1f}s'
        return _pct(value(r, key) or 0, 1 if key == "fields" else 0)

    tabs, views = [], []
    for i, (key, en, ja, n_en, n_ja, lower) in enumerate(metrics):
        known = [value(r, key) for r in summary if value(r, key) is not None]
        top = 1.0 if key in ("decision", "fields", "perfect") else (max(known) or 1.0)
        ordered = sorted(summary, key=lambda r: (value(r, key) is None,
                                                  (value(r, key) or 0) * (1 if lower else -1)))
        rows = []
        shown: dict = {}
        for r in ordered:
            t, how_e, how_j = describe(r["system"])
            val = value(r, key)
            # ties share a rank (eight setups at 75% are all "1")
            shown_val = label(r, key)
            if shown_val != shown.get("last"):
                shown["rank"], shown["last"] = ordered.index(r) + 1, shown_val
            rank = shown["rank"]
            w = 0 if val is None else max(1.5, val / top * 100)
            tip = (f"{t}\nRight decision {_pct(r['decision_accuracy'])} · fields {_pct(r['field_accuracy'], 1)} · "
                   f"perfect {_pct(r['doc_exact'])}\nCost {_usd(r)} · {r['p50_latency_s']:.1f}s · "
                   f"wrong registrations {r['unsafe_auto_registrations']}")
            is_best = r["system"] == chosen
            rows.append(
                f'<div class="srow{" chosen" if is_best else ""}" data-tip="{html.escape(tip)}">'
                f'<span class="rank">{rank}</span><div class="sname"><b>{html.escape(t)}</b>'
                + (f'<span class="badge">{_t("In use", "採用中")}</span>' if is_best else "")
                + f'{_t(how_e, how_j, tag="small")}</div><div class="strack"><i style="width:{w:.1f}%"></i></div>'
                f'<b class="sval">{label(r, key)}</b></div>')
        tabs.append(f'<button role="tab" data-view="{key}" aria-selected="{"true" if i == 0 else "false"}">{_t(en, ja)}</button>')
        views.append(f'<div class="view" data-view="{key}" role="tabpanel"{"" if i == 0 else " hidden"}>'
                     f'{_t(n_en, n_ja, tag="p", cls="vnote")}{"".join(rows)}</div>')
    safe_html = ""
    if worst_unsafe == 0:
        safe_html = (f'<div class="safe">{ICONS["shield"]}<div>'
                     + _t(f"0 wrong registrations for all {len(summary)} setups.", f"{len(summary)}構成すべてで誤登録0件。", tag="b")
                     + _t("Every setup is equally safe. They differ in how much they read right, cost and speed.",
                          "安全性はどれも同じ。違いは読み取りの正確さ・費用・速さです。", tag="span") + "</div></div>")
    compare_html = (safe_html + f'<div class="tabs" role="tablist">{"".join(tabs)}</div>{"".join(views)}')

    # --- full table (for exact numbers and screen readers) ---------------------------------------------
    rows = []
    for r in summary:
        t, en, ja = describe(r["system"])
        is_best = r["system"] == chosen
        unsafe = r["unsafe_auto_registrations"]
        safe = (f'<span class="pill {"ok" if unsafe == 0 else "bad"}">{ICONS["check"] if unsafe == 0 else ICONS["x"]}'
                f'{unsafe}</span>')
        rows.append(
            f'<tr class="{"chosen" if is_best else ""}"><td><div class="sys"><b>{html.escape(t)}</b>'
            + (f'<span class="badge">{_t("In use", "採用中")}</span>' if is_best else "")
            + f'</div>{_t(en, ja, tag="small")}</td><td class="c">{safe}</td>'
            f'<td class="n">{_pct(r["decision_accuracy"])}</td><td class="n">{_pct(r["field_accuracy"], 1)}</td>'
            f'<td class="n">{_pct(r["doc_exact"])}</td><td class="n">{_usd(r)}</td>'
            f'<td class="n">{r["calls_per_invoice"]:.2f}</td><td class="n">{r["p50_latency_s"]:.1f}s</td></tr>')
    table_html = (
        f'<details class="more"><summary>{_t("Show all numbers as a table", "すべての数字を表で見る")}</summary>'
        '<div class="tablewrap"><table><thead><tr>'
        f'<th>{_t("AI setup", "AI構成")}</th><th class="c">{_t("Wrong registrations", "誤登録")}</th>'
        f'<th class="n">{_t("Right decision", "正しい判断")}</th><th class="n">{_t("Fields right", "項目の正解率")}</th>'
        f'<th class="n">{_t("Read perfectly", "完全一致")}</th><th class="n">{_t("Cost / invoice", "費用/件")}</th>'
        f'<th class="n">{_t("AI calls", "AI呼び出し")}</th><th class="n">{_t("Time", "時間")}</th>'
        f'</tr></thead><tbody>{"".join(rows)}</tbody></table></div>'
        + _t("+ = one model's price is not published, so only the other calls are counted. n/a = no published price at all.",
             "+ ＝1つのモデルは価格非公開のため、他の呼び出し分のみ計上。n/a ＝価格が公開されていない構成。", tag="p", cls="muted foot")
        + "</details>")

    conditions = "".join(f'<li><b>{_t(en, ja)}</b> {_t(d_en, d_ja)}</li>' for _, en, ja, d_en, d_ja in VARIANTS)
    body = f"""
<section class="hero">
  {_t("Benchmark", "ベンチマーク", tag="div", cls="eyebrow")}
  {_t("How well does the AI read invoices?", "AIは請求書をどれだけ正しく読めるか", tag="h1")}
  {_t(f"We tested {len(summary)} AI setups on the {n_docs} sample invoices. Each invoice was tested 3 ways: clean, crooked and blurry.",
      f"{len(summary)}通りのAI構成を、{n_docs}件のサンプル請求書で試しました。各請求書を「きれい・傾き・ぼやけ」の3通りでテスト。", tag="p")}
</section>

<section class="card chosen-card">
  <div class="chosen-head">
    <div>{_t("The setup we use", "採用している構成", tag="div", cls="eyebrow")}<h2>{html.escape(title)}</h2>{_t(how_en, how_ja, tag="p", cls="muted")}</div>
    <div class="flow"><span>{_t("2 AIs read", "2つのAIが読む")}</span>{ICONS["arrow"]}<span>{_t("Agree?", "一致？")}</span>{ICONS["arrow"]}
      <span>{_t("If not, a 3rd AI decides", "不一致なら3つ目が判定")}</span>{ICONS["arrow"]}<span>{_t("Checks", "チェック")}</span></div>
  </div>
  <div class="tiles">{tiles_html}</div>
</section>

<section class="card">
  {_t(f"All {tests} tests at a glance", f"全{tests}テストをひと目で", tag="h2")}
  {_t("Each square is one invoice read once by the setup in use. Hover or tap a square for details.",
      "1つの四角＝採用構成で1件の請求書を1回読んだ結果。四角にマウスを合わせると詳細が見られます。", tag="p", cls="muted")}
  <div class="stack" role="img" aria-label="{total['ok']} right, {total['warn']} sent to a person, {total['bad']} wrong">{stack}</div>
  <div class="stacklegend">{stack_legend}</div>
  {matrix_html}
  {key_html}
  {note_html}
</section>

<section class="card">
  {_t(f"Compare the {len(summary)} AI setups", f"{len(summary)}通りのAI構成を比較", tag="h2")}
  {_t("Pick what to compare. Best is at the top. The setup we use is highlighted.",
      "比べたい項目を選んでください。上ほど良い結果です。採用中の構成は色付きで表示。", tag="p", cls="muted")}
  {compare_html}
  {table_html}
</section>

<section class="card how">
  {_t("How we measured", "測り方", tag="h2")}
  <ul>
    <li>{_t("The right answers were written down by reading each invoice image, separately from the AI models being tested, and checked with math tests (lines add up to totals, tax is right). A person should still spot-check them.",
             "正解データは、テスト対象のAIとは別に各請求書の画像を読んで作り、計算テスト（明細の合計・税額）で確認しました。念のため人による抜き取り確認をおすすめします。")}</li>
    <li>{_t("Test conditions:", "テスト条件：")}<ul>{conditions}</ul></li>
    <li>{_t("Wrong registration = the system would have put an invoice into accounting with wrong data, or one that a person should have checked first.",
             "誤登録＝誤ったデータで登録した、または人が確認すべき請求書を登録したケース。")}</li>
    <li>{_t("Right decision = the same choice a careful person would make: register it, send it to a person, or stop it as a duplicate.",
             "正しい判断＝注意深い担当者と同じ判断（登録・人へ回す・重複として停止）。")}</li>
    <li>{_t("Time is the middle (typical) wait for the AI to answer one invoice.", "所要時間は、1件のAI応答にかかる時間の中央値です。")}</li>
  </ul>
</section>"""
    return _page(back_href, body)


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
.stack{display:flex;gap:2px;height:20px;border-radius:6px;overflow:hidden;margin-top:4px}
.stack i{display:block;min-width:4px}.stack .ok,.sw.ok{background:var(--f-ok)}.stack .warn,.sw.warn{background:var(--f-warn)}.stack .bad,.sw.bad{background:var(--f-bad)}
.stacklegend{display:flex;flex-wrap:wrap;gap:8px 28px;margin:12px 0 22px}
.sl{display:flex;align-items:center;gap:8px;color:var(--muted)}.sl b{font-size:24px;color:var(--text);font-variant-numeric:tabular-nums;line-height:1}
.sw{display:inline-grid;place-items:center;width:14px;height:14px;border-radius:4px;flex:none;color:var(--on-f)}
.sl .sw{width:24px;height:24px;border-radius:6px}.sl .sw svg{width:15px;height:15px}.sl.bad b{color:var(--text)}
.matrix{display:grid;grid-template-columns:170px minmax(0,1fr) 200px;gap:10px 18px;align-items:center}
.cells{display:grid;grid-template-columns:repeat(var(--n),minmax(0,1fr));gap:6px;max-width:calc(var(--n) * 56px)}
.cols .col{text-align:center;font-size:11px;color:var(--faint);font-variant-numeric:tabular-nums;cursor:default}
.mlabel b{display:block}.mlabel small,.mstat small{display:block;color:var(--muted);font-size:12px;line-height:1.35}
.mlabel.head small{color:var(--faint)}
.mstat{font-size:13px;line-height:1.4}.mstat b{display:block}.mstat .w{display:block;color:var(--warn)}.mstat .b{display:block;color:var(--bad)}
.cell{aspect-ratio:1;border-radius:8px;display:grid;place-items:center;color:var(--on-f);cursor:default;outline:none;
transition:transform .08s}.cell svg{width:46%;height:46%;stroke-width:2.4}
.cell.ok{background:var(--f-ok)}.cell.warn{background:var(--f-warn)}.cell.bad{background:var(--f-bad)}
.cell.none{background:var(--track)}.cell.expect{background:var(--track);color:var(--muted);border:1px dashed var(--border)}
.cell:hover,.cell:focus-visible{transform:scale(1.08);box-shadow:0 0 0 2px var(--surface),0 0 0 4px var(--text)}
.key{display:flex;flex-wrap:wrap;gap:8px 18px;align-items:center;margin-top:18px;font-size:12px;color:var(--muted)}
.key>span{display:inline-flex;align-items:center;gap:6px}.key svg{width:15px;height:15px}.key .sep{width:1px;height:16px;background:var(--border)}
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
.how ul{margin:8px 0 0;padding-left:20px}.how li{margin:6px 0}.how li ul{margin:4px 0}
.foot{font-size:12px;margin:10px 0 0}.empty{text-align:center;color:var(--muted);padding:48px}
#tip{position:fixed;pointer-events:none;z-index:10;background:var(--text);color:var(--bg);padding:6px 10px;border-radius:8px;font-size:12px;
max-width:340px;white-space:pre-line;opacity:0;transition:opacity .1s;box-shadow:0 4px 16px rgba(0,0,0,.2)}#tip.on{opacity:1}
@media (max-width:900px){.tiles{grid-template-columns:1fr 1fr}.brand small{display:none}.matrix{grid-template-columns:120px minmax(0,1fr)}.mstat{grid-column:2;margin:-4px 0 6px}.mlabel small{display:none}.matrix>div:empty{display:none}}
@media (max-width:560px){.flow{display:none}.matrix{grid-template-columns:1fr;gap:6px}.mstat{grid-column:auto;margin:0 0 12px}.mlabel.head{display:none}.cells{gap:4px}.cell{border-radius:5px}.srow{grid-template-columns:18px minmax(0,1fr) auto;grid-template-areas:'r n v' 'r b b';gap:4px 10px}.rank{grid-area:r}.sname{grid-area:n}.strack{grid-area:b}.sval{grid-area:v}.tiles{grid-template-columns:1fr}.hero h1{font-size:24px}main{padding:20px 14px 40px}.back span{display:none}}
@media (forced-colors:active){.track i,.strack i,.stack i{background:CanvasText}.cell{border:1px solid CanvasText}}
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
  document.querySelectorAll(".tabs [data-view]").forEach(function(b){b.onclick=function(){
    var k=b.getAttribute("data-view");
    document.querySelectorAll(".tabs [data-view]").forEach(function(x){x.setAttribute("aria-selected",x===b?"true":"false");});
    document.querySelectorAll(".view").forEach(function(v){v.hidden=v.getAttribute("data-view")!==k;});
  };});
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
