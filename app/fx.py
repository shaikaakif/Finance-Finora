"""Approximate FX to INR: one free daily refresh, offline fallback rates."""

from __future__ import annotations

import json
import logging
import re
import urllib.request
from datetime import date
from decimal import Decimal, InvalidOperation
from pathlib import Path

log = logging.getLogger(__name__)

RATES_URL = "https://open.er-api.com/v6/latest/INR"
CACHE_NAME = "fx_rates.json"

# Approximate INR per 1 unit of currency. Used when the daily fetch is unavailable.
DEFAULT_RATES: dict[str, str] = {
    "INR": "1", "USD": "88.0", "EUR": "96.0", "GBP": "112.0", "AED": "24.0",
    "SAR": "23.5", "QAR": "24.2", "KWD": "287.0", "OMR": "229.0", "BHD": "233.0",
    "JPY": "0.57", "CNY": "12.2", "SGD": "65.0", "CAD": "63.0", "AUD": "58.0",
    "CHF": "99.0", "MYR": "20.0", "THB": "2.6", "IDR": "0.0053", "PHP": "1.5",
    "BDT": "0.72", "PKR": "0.31", "LKR": "0.29", "NPR": "0.55", "ZAR": "4.7",
    "BRL": "16.0", "RUB": "1.0", "KRW": "0.064", "HKD": "11.3", "NZD": "53.0",
    "TRY": "2.6", "EGP": "1.8", "NGN": "0.055",
}

SYMBOLS = [("₹", "INR"), ("$", "USD"), ("€", "EUR"), ("£", "GBP"),
           ("¥", "JPY"), ("₩", "KRW"), ("฿", "THB")]

WORDS = {
    "canadian dollar": "CAD", "australian dollar": "AUD", "singapore dollar": "SGD",
    "swiss franc": "CHF", "us dollar": "USD", "dollar": "USD", "dollars": "USD",
    "usd": "USD", "euro": "EUR", "euros": "EUR", "eur": "EUR",
    "pound": "GBP", "pounds": "GBP", "gbp": "GBP", "sterling": "GBP",
    "dirham": "AED", "dirhams": "AED", "aed": "AED",
    "riyal": "SAR", "riyals": "SAR", "sar": "SAR",
    "yen": "JPY", "jpy": "JPY", "yuan": "CNY", "cny": "CNY",
    "rupee": "INR", "rupees": "INR", "inr": "INR", "rs": "INR",
    "won": "KRW", "krw": "KRW", "baht": "THB", "thb": "THB",
    "ringgit": "MYR", "myr": "MYR", "rupiah": "IDR", "idr": "IDR",
    "peso": "PHP", "pesos": "PHP", "php": "PHP", "taka": "BDT", "bdt": "BDT",
    "canadian dollars": "CAD", "cad": "CAD", "aud": "AUD", "sgd": "SGD", "chf": "CHF",
    "rand": "ZAR", "zar": "ZAR", "real": "BRL", "brl": "BRL", "ruble": "RUB",
    "rubl": "RUB", "rub": "RUB", "lira": "TRY", "try": "TRY", "hkd": "HKD",
    "nzd": "NZD", "pakistani rupee": "PKR", "pkr": "PKR", "npr": "NPR",
    "lkr": "LKR",
}


def detect(text: str) -> str | None:
    """Currency explicitly named in the message, or None."""
    lower = (text or "").lower()
    for symbol, code in SYMBOLS:
        if symbol in text:
            return code
    for word in sorted(WORDS, key=len, reverse=True):
        if re.search(rf"\b{re.escape(word)}\b", lower):
            return WORDS[word]
    return None


def _cache_path(data_dir: Path) -> Path:
    return Path(data_dir) / CACHE_NAME


def rates(data_dir: Path) -> dict[str, Decimal]:
    cached: dict[str, str] = {}
    try:
        payload = json.loads(_cache_path(data_dir).read_text(encoding="utf-8"))
        cached = payload.get("rates") or {}
    except (OSError, ValueError):
        pass
    merged = dict(DEFAULT_RATES)
    merged.update(cached)
    result: dict[str, Decimal] = {}
    for code, value in merged.items():
        try:
            rate = Decimal(str(value))
        except InvalidOperation:
            continue
        if rate > 0:
            result[code.upper()] = rate
    return result


def convert(amount: Decimal, code: str, data_dir: Path) -> tuple[Decimal, Decimal] | None:
    """Return (INR amount, rate used) rounded to paise, or None if unknown."""
    rate = rates(data_dir).get(code.upper())
    if rate is None:
        return None
    return (amount * rate).quantize(Decimal("0.01")), rate


def refresh(data_dir: Path) -> bool:
    """Fetch today's rates. Blocking; call from a worker thread. Silent on failure."""
    path = _cache_path(data_dir)
    try:
        existing = json.loads(path.read_text(encoding="utf-8"))
        if existing.get("date") == date.today().isoformat():
            return True
    except (OSError, ValueError):
        pass
    try:
        with urllib.request.urlopen(RATES_URL, timeout=10) as response:
            payload = json.loads(response.read().decode("utf-8"))
        if payload.get("result") != "success":
            return False
        inverse: dict[str, str] = {}
        for code, quote in (payload.get("rates") or {}).items():
            try:
                quote_value = Decimal(str(quote))
            except InvalidOperation:
                continue
            if quote_value > 0:
                inverse[code.upper()] = str((Decimal("1") / quote_value).quantize(Decimal("0.000001")))
        if not inverse:
            return False
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({
            "date": date.today().isoformat(),
            "source": RATES_URL,
            "rates": inverse,
        }), encoding="utf-8")
        return True
    except (OSError, ValueError) as exc:
        log.warning("FX refresh skipped: %s", type(exc).__name__)
        return False
