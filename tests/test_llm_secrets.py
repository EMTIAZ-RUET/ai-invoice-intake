"""The AI key must never reach saved error messages."""

from invoice_intake.adapters.llm import LLMError, scrub_secrets


def test_key_is_masked_in_errors(monkeypatch):
    monkeypatch.setenv("LITOL_API_KEY", "abcSECRETvalue123")
    err = LLMError('HTTP 401: {"error":"invalid key abcSECRETvalue123 (sk-ab...x9Zq)"} Bearer abcSECRET')
    text = str(err)
    assert "SECRET" not in text and "sk-ab" not in text
    assert "HTTP 401" in text


def test_normal_text_untouched(monkeypatch):
    monkeypatch.delenv("LITOL_API_KEY", raising=False)
    assert scrub_secrets("HTTP 500: upstream timeout") == "HTTP 500: upstream timeout"
