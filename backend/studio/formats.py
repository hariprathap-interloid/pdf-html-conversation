"""Value formatting for data-field and chart axes (see docs/template-spec.md §3, data-field).

Locale-neutral: ',' groups thousands, '.' is the decimal mark. Formatting never raises on bad
data: it returns the raw text plus a warning message instead.
"""
from __future__ import annotations

import math
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from typing import Any

FORMATS = ("text", "number", "currency", "percent", "date")

CURRENCY_SYMBOLS = {
    "USD": "$", "EUR": "€", "GBP": "£", "INR": "₹", "JPY": "¥", "CNY": "¥", "KRW": "₩",
    "AUD": "A$", "CAD": "C$", "NZD": "NZ$", "SGD": "S$", "HKD": "HK$", "CHF": "CHF ",
    "AED": "AED ", "SAR": "SAR ", "ZAR": "R", "BRL": "R$", "MXN": "MX$", "RUB": "₽", "TRY": "₺",
}


class FormatError(ValueError):
    """Bad formatting options in the template (a template bug, not a data problem)."""


def to_number(value: Any) -> float | int | None:
    """int/float/Decimal/numeric string -> number; anything else -> None."""
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return None if isinstance(value, float) and not math.isfinite(value) else value
    if isinstance(value, Decimal):
        return float(value)
    if isinstance(value, str):
        s = value.strip().replace(",", "")
        if not s:
            return None
        try:
            d = Decimal(s)
        except InvalidOperation:
            return None
        if not d.is_finite():
            return None
        return int(d) if d == d.to_integral_value() and "." not in s and "e" not in s.lower() else float(d)
    return None


def _group(v: float | int, decimals: int | None) -> str:
    if decimals is None:
        if isinstance(v, int) or float(v).is_integer() and abs(v) < 1e15:
            return f"{int(v):,}"
        return f"{v:,.6f}".rstrip("0").rstrip(".")
    return f"{v:,.{decimals}f}"


def compact(v: float | int, decimals: int | None = None) -> str:
    d = 1 if decimals is None else decimals
    a = abs(v)
    for size, suffix in ((1e12, "T"), (1e9, "B"), (1e6, "M"), (1e3, "k")):
        if a >= size:
            s = f"{v / size:.{d}f}"
            if decimals is None and "." in s:
                s = s.rstrip("0").rstrip(".")
            return s + suffix
    return _group(v, 0 if decimals is None and float(v).is_integer() else decimals)


def currency_symbol(code: str) -> str:
    c = (code or "USD").strip()
    return CURRENCY_SYMBOLS.get(c.upper(), c if len(c) <= 2 else c + " ")


def format_value(value: Any, fmt: str = "text", *, decimals: int | None = None, currency: str = "USD",
                 percent_scale: str = "fraction", date_format: str = "%Y-%m-%d",
                 use_compact: bool = False) -> tuple[str, str | None]:
    """Return (text, warning_or_None). value must not be None/MISSING (callers handle empties)."""
    if fmt not in FORMATS:
        raise FormatError(f"unknown data-format {fmt!r}; use one of {', '.join(FORMATS)}")
    if percent_scale not in ("fraction", "whole"):
        raise FormatError(f"data-percent-scale must be 'fraction' or 'whole', got {percent_scale!r}")

    if fmt == "text":
        if isinstance(value, bool):
            return ("Yes" if value else "No"), None
        if isinstance(value, (dict, list)):
            return "", f"expected a single value, got {type(value).__name__}"
        if isinstance(value, float) and value.is_integer():
            return str(int(value)), None
        return str(value), None

    if fmt == "date":
        if isinstance(value, datetime | date):
            d = value
        else:
            try:
                d = datetime.fromisoformat(str(value).strip().replace("Z", "+00:00"))
            except ValueError:
                return str(value), f"not an ISO date: {str(value)[:40]!r}"
        try:
            return d.strftime(date_format), None
        except ValueError as e:
            raise FormatError(f"bad data-date-format {date_format!r}: {e}") from None

    num = to_number(value)
    if num is None:
        return str(value), f"not a number for format '{fmt}': {str(value)[:40]!r}"

    if fmt == "number":
        return (compact(num, decimals) if use_compact else _group(num, decimals)), None
    if fmt == "currency":
        sym = currency_symbol(currency)
        body = compact(abs(num), decimals) if use_compact else _group(abs(num), 2 if decimals is None else decimals)
        return ("-" if num < 0 else "") + sym + body, None
    # percent
    pct = num * 100 if percent_scale == "fraction" else num
    return _group(pct, 1 if decimals is None else decimals) + "%", None
