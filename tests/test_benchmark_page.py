"""The benchmark page renders from the stored results and names no AI provider/gateway."""

from invoice_intake.web import benchmark_page


def test_page_shows_the_setup_in_use_and_every_setup():
    summary, per_doc = benchmark_page.load()
    page = benchmark_page.render(chosen=benchmark_page.DEFAULT_SYSTEM)
    assert "DeepSeek V4.1 Flash + GLM 5.3 Flash" in page and "MiniMax M3 decides" in page
    assert page.count("<tr") >= len(summary)  # the full table, one row per setup
    tests = [d for r in per_doc if r["system"] == benchmark_page.DEFAULT_SYSTEM and r.get("rep", 0) == 0 for d in r["docs"]]
    assert page.count('class="cell ok') + page.count('class="cell warn') + page.count('class="cell bad') == len(tests)
    assert page.count('class="view"') == 5  # one bar chart per thing to compare
    assert "litol" not in page.lower()


def test_system_key_matches_benchmark_names():
    models = ["deepseek/deepseek-v4.1-flash", "zhipu/glm-5.3-flash", "minimax/minimax-m3"]
    assert benchmark_page.system_key(models) == benchmark_page.DEFAULT_SYSTEM
    assert benchmark_page.system_key(models[:2]) == "pair:deepseek-v4.1-flash+glm-5.3-flash"
    assert benchmark_page.system_key([]) == ""


def test_page_without_results_says_how_to_make_them():
    assert "make bench" in benchmark_page.render(summary=[], per_doc=[])
