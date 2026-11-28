"""Money parsing and formatting. Financial arithmetic stays in Decimal."""

from __future__ import annotations

import re
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP

CENT = Decimal("0.01")
SYMBOLS = {"INR": "₹", "USD": "$", "EUR": "€", "GBP": "£", "AED": "د.إ"}


def money(value: Decimal | float | int | str) -> Decimal:
    try:
        return Decimal(str(value)).quantize(CENT, rounding=ROUND_HALF_UP)
    except (InvalidOperation, ValueError):
        return Decimal("0.00")


_AMOUNT_RE = re.compile(
    r"(?:₹|\$|€|£|rs\.?|inr|usd)?\s*"
    r"(\d{1,3}(?:,\d{2,3})+(?:\.\d{1,2})?|\d+(?:\.\d{1,2})?)"
    r"\s*(k|thousand|lakh|lac|lakhs|cr|crore)?",
    re.IGNORECASE,
)


def parse_amount(text: str) -> Decimal | None:
    if not text:
        return None
    match = _AMOUNT_RE.search(text)
    if not match:
        return None
    try:
        value = Decimal(match.group(1).replace(",", ""))
    except InvalidOperation:
        return None
    unit = (match.group(2) or "").lower()
    if unit == "k" or unit == "thousand":
        value *= 1000
    elif unit in {"lakh", "lac", "lakhs"}:
        value *= 100000
    elif unit in {"cr", "crore"}:
        value *= 10000000
    if value <= 0:
        return None
    return money(value)


def indian_group(value: Decimal) -> str:
    number = f"{value:.2f}"
    whole, _, frac = number.partition(".")
    negative = whole.startswith("-")
    whole = whole.lstrip("-")
    if len(whole) <= 3:
        grouped = whole
    else:
        head, tail = whole[:-3], whole[-3:]
        parts = []
        while len(head) > 2:
            parts.insert(0, head[-2:])
            head = head[:-2]
        parts.insert(0, head)
        grouped = ",".join(parts) + "," + tail
    return ("-" if negative else "") + grouped + "." + frac


def fmt(value: Decimal | float | int | str, currency: str = "INR", decimals: bool = False) -> str:
    amount = money(value)
    symbol = SYMBOLS.get(currency.upper(), currency.upper() + " ")
    body = indian_group(amount) if currency.upper() == "INR" else f"{amount:,.2f}"
    if not decimals and body.endswith(".00"):
        body = body[:-3]
    if body.startswith("-"):
        return f"-{symbol}{body[1:]}"
    return f"{symbol}{body}"


def pct(part: Decimal, whole: Decimal) -> str:
    if whole <= 0:
        return "0%"
    return f"{(part / whole * 100).quantize(Decimal('1'), rounding=ROUND_HALF_UP)}%"
