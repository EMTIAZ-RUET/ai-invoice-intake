"""Deterministic normalisation of what the model transcribed.

The model is asked to copy values *as printed*; everything that needs a rule
(era dates, the triangle minus sign, tax rate -> tax code) is done here in code,
where it is testable and cannot hallucinate.
"""

from __future__ import annotations

import re
import unicodedata
from datetime import date

ERAS = {"令和": 2018, "平成": 1988, "昭和": 1925, "R": 2018, "H": 1988, "S": 1925}
NEGATIVE_MARKS = ("△", "▲", "-", "−", "ー", "▲", "－")
TAX_CODE_BY_RATE = {10: "T10", 8: "T08"}


class NormalizationError(ValueError):
    pass


def nfkc(text: str) -> str:
    return unicodedata.normalize("NFKC", text)


def to_int(value) -> int | None:
    """'△30,000' -> -30000, '¥1,250' -> 1250, 1250.0 -> 1250. None stays None."""
    if value is None:
        return None
    if isinstance(value, bool):
        raise NormalizationError(f"not an amount: {value!r}")
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        if value != int(value):
            raise NormalizationError(f"amount has decimals: {value!r}")
        return int(value)
    text = nfkc(str(value)).strip()
    if text in ("", "null", "None", "-", "—"):
        return None
    negative = False
    if text.startswith(NEGATIVE_MARKS) or text.startswith("("):
        negative = True
    digits = re.sub(r"[^\d.]", "", text)
    if not digits:
        raise NormalizationError(f"not an amount: {value!r}")
    if "." in digits:
        whole, _, frac = digits.partition(".")
        if frac.strip("0"):
            raise NormalizationError(f"amount has decimals: {value!r}")
        digits = whole
    number = int(digits)
    return -number if negative else number


def parse_date(raw) -> str:
    """Copy-as-printed date -> 'YYYY-MM-DD'. Handles 2026年1月7日, 2026/01/18, 令和8年2月5日."""
    if raw is None or str(raw).strip() == "":
        raise NormalizationError("date is missing")
    text = nfkc(str(raw)).strip().replace(" ", "")
    era_match = re.match(r"^(令和|平成|昭和|[RHS])\.?(元|\d{1,2})[年./-](\d{1,2})[月./-](\d{1,2})日?$", text)
    if era_match:
        era, year, month, day = era_match.groups()
        year_num = 1 if year == "元" else int(year)
        return _iso(ERAS[era] + year_num, int(month), int(day), raw)
    match = re.match(r"^(\d{4})[年./-](\d{1,2})[月./-](\d{1,2})日?$", text)
    if match:
        return _iso(int(match.group(1)), int(match.group(2)), int(match.group(3)), raw)
    raise NormalizationError(f"unrecognised date format: {raw!r}")


def _iso(year: int, month: int, day: int, raw) -> str:
    try:
        return date(year, month, day).isoformat()
    except ValueError as exc:
        raise NormalizationError(f"not a real date: {raw!r}") from exc


def tax_code_for_rate(rate) -> str | None:
    if rate is None:
        return None
    try:
        number = float(nfkc(str(rate)).replace("%", "").strip())
    except ValueError:
        return None
    if number < 1:  # 0.1 -> 10
        number *= 100
    return TAX_CODE_BY_RATE.get(round(number))


def clean_text(value) -> str:
    if value is None:
        return ""
    return re.sub(r"\s+", " ", nfkc(str(value))).strip()


def comparable_text(value) -> str:
    """Key for comparing descriptions across models / against ground truth: ignore spacing and width."""
    text = clean_text(value).lower()
    return re.sub(r"[\s・･()（）\[\]]", "", text)


def normalize_invoice_number(value) -> str:
    return re.sub(r"\s+", "", nfkc(str(value or ""))).upper()
