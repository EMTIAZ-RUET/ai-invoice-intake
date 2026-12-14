"""The benchmark page renders from the stored results and names no AI provider/gateway."""

from invoice_intake.web import benchmark_page


def test_page_shows_the_setup_in_use_and_every_setup():
    summary, per_doc = benchmark_page.load()
    page = benchmark_page.render(chosen=benchmark_page.DEFAULT_SYSTEM)
    assert "DeepSeek V4.1 Flash + GLM 5.3 Flash" in page and "MiniMax M3 decides ties" in page
    assert page.count("<tr") >= len(summary)  # the full table, one row per pipeline
    assert page.count('class="cm-cell') == 9 * 4  # a 3x3 confusion matrix for all conditions + each of the 3
    for term in ("Confusion matrix", "Precision", "Recall", "Field-level accuracy", "Exact match", "Error analysis"):
        assert term in page
    assert "gateway" not in page.lower()


def test_metrics_of_the_production_pipeline():
    summary, per_doc = benchmark_page.load()
    m = benchmark_page.evaluate(benchmark_page._cases(per_doc, benchmark_page.DEFAULT_SYSTEM))
    assert m["n"] == 36 and m["fp"] == 0 and m["precision"] == 1.0
    assert m["tp"] + m["fn"] == sum(1 for c in benchmark_page._cases(per_doc, benchmark_page.DEFAULT_SYSTEM)
                                    if c["expected"] == "auto_register")
    assert sum(m["confusion"].values()) == 36
    card = benchmark_page.headline()
    assert card["precision"] == 1.0 and card["test_cases"] == 36 and card["pipelines"] == len(summary)


def test_system_key_matches_benchmark_names():
    models = ["deepseek/deepseek-v4.1-flash", "zhipu/glm-5.3-flash", "minimax/minimax-m3"]
    assert benchmark_page.system_key(models) == benchmark_page.DEFAULT_SYSTEM
    assert benchmark_page.system_key(models[:2]) == "pair:deepseek-v4.1-flash+glm-5.3-flash"
    assert benchmark_page.system_key([]) == ""


def test_page_without_results_says_how_to_make_them():
    assert "make bench" in benchmark_page.render(summary=[], per_doc=[])
