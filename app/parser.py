"""Deterministic natural-language transaction parsing."""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Any

from .dates import parse_date, parse_time, today_local
from .money import parse_amount
from . import fx

EXPENSE_VERBS = r"spent|spend|paid|pay|bought|buy|purchased|purchase|charged|debit(?:ed)?|debts?"
INCOME_VERBS = r"received|receive|earned|earn|got|get|credited|credit|income"
TRANSFER_VERBS = r"transferred|transfer|moved|move"
REFUND_WORDS = r"refund|refunded|cashback|reimbursed"

CATEGORY_HINTS = [
    ("groceries", "Groceries"), ("grocery", "Groceries"), ("vegetables", "Groceries"),
    ("supermarket", "Groceries"),
    ("lunch", "Food"), ("dinner", "Food"), ("breakfast", "Food"), ("food", "Food"),
    ("restaurant", "Food"), ("cafe", "Food"), ("coffee", "Food"), ("swiggy", "Food"),
    ("zomato", "Food"), ("snack", "Food"),
    ("petrol", "Transport"), ("fuel", "Transport"), ("diesel", "Transport"),
    ("uber", "Transport"), ("ola", "Transport"), ("bus", "Transport"), ("train", "Transport"),
    ("metro", "Transport"), ("auto", "Transport"), ("taxi", "Transport"), ("parking", "Transport"),
    ("book", "Education"), ("notebook", "Education"), ("course", "Education"),
    ("tuition", "Education"), ("fees", "Education"), ("exam", "Education"), ("college", "Education"),
    ("laptop", "Technology"), ("phone", "Technology"), ("mobile", "Technology"),
    ("software", "Technology"), ("gadget", "Technology"), ("headphone", "Technology"),
    ("charger", "Technology"), ("computer", "Technology"),
    ("clothes", "Shopping"), ("shirt", "Shopping"), ("shoes", "Shopping"), ("shopping", "Shopping"),
    ("amazon", "Shopping"), ("flipkart", "Shopping"),
    ("medicine", "Health"), ("doctor", "Health"), ("hospital", "Health"), ("pharmacy", "Health"),
    ("gym", "Health"), ("dental", "Health"), ("health", "Health"),
    ("movie", "Entertainment"), ("game", "Entertainment"), ("concert", "Entertainment"),
    ("entertainment", "Entertainment"),
    ("internet", "Bills"), ("electricity", "Bills"), ("water bill", "Bills"), ("rent", "Bills"),
    ("recharge", "Bills"), ("gas", "Bills"), ("bill", "Bills"), ("maintenance", "Bills"),
    ("subscription", "Subscriptions"), ("netflix", "Subscriptions"), ("spotify", "Subscriptions"),
    ("youtube", "Subscriptions"), ("hosting", "Subscriptions"), ("domain", "Subscriptions"),
    ("family", "Family"), ("father", "Family"), ("mother", "Family"), ("parents", "Family"),
    ("brother", "Family"), ("sister", "Family"),
    ("charity", "Charity"), ("donation", "Charity"), ("donated", "Charity"),
    ("travel", "Travel"), ("flight", "Travel"), ("hotel", "Travel"), ("trip", "Travel"),
    ("visa", "Travel"),
    ("salary", "Salary"), ("client", "Freelance"), ("freelance", "Freelance"),
    ("project", "Software"), ("gift", "Gifts"), ("birthday", "Gifts"),
]

DATE_WORDS = re.compile(
    r"\b(today|yesterday|day before yesterday|last\s+\w+day|this\s+\w+day|on\s+\w+day|"
    r"(?:on\s+)?\d{1,2}(?:st|nd|rd|th)?\s+(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)\w*"
    r"(?:\s+20\d{2})?|\d{4}-\d{1,2}-\d{1,2}|\d{1,2}[/-]\d{1,2}[/-]20\d{2}|"
    r"at\s+\d{1,2}(?::\d{2})?\s*(?:am|pm)?)\b",
    re.IGNORECASE,
)


@dataclass
class ParsedTransaction:
    type: str = "expense"
    amount: Decimal | None = None
    description: str = ""
    category: str | None = None
    account: str | None = None
    to_account: str | None = None
    when: date | None = None
    time: str | None = None
    merchant: str | None = None
    currency: str | None = None
    missing: list[str] | None = None

    def __post_init__(self) -> None:
        if self.missing is None:
            self.missing = []


def _keyword_amount(text: str) -> Decimal | None:
    match = re.search(
        rf"(?:{EXPENSE_VERBS}|{INCOME_VERBS}|{TRANSFER_VERBS}|{REFUND_WORDS}|for|on|of)\s+"
        r"(?:₹|\$|€|£|rs\.?|inr)?\s*"
        r"(\d{1,3}(?:,\d{2,3})+(?:\.\d{1,2})?|\d+(?:\.\d{1,2})?)\s*"
        r"(k|thousand|lakh|lac|lakhs|cr|crore)?",
        text,
        re.IGNORECASE,
    )
    if not match:
        return None
    return parse_amount(match.group(0))


def _clean_description(text: str) -> str:
    cleaned = DATE_WORDS.sub(" ", text)
    cleaned = re.sub(
        rf"\b({EXPENSE_VERBS}|{INCOME_VERBS}|{TRANSFER_VERBS}|{REFUND_WORDS})\b",
        " ", cleaned, flags=re.IGNORECASE,
    )
    cleaned = re.sub(r"(?:₹|\$|€|£|rs\.?|inr)\s*\d[\d,.]*(?:\s*(?:k|thousand|lakh|lac|lakhs|cr|crore))?", " ", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"\b\d[\d,.]*(?:\s*(?:k|thousand|lakh|lac|lakhs|cr|crore))?\b", " ", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(
        r"\b(?:usd|inr|eur|gbp|aed|sar|jpy|cny|dollars?|euros?|pounds?|dirhams?|"
        r"riyals?|rupees?|yen|yuan|won|baht|ringgit|rupiah|pesos?|taka)\b",
        " ", cleaned, flags=re.IGNORECASE,
    )
    cleaned = re.sub(r"\b(?:on|for|from|to|of|at|in|into)\b", " ", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"\b(?:my|the|a|an|some|new)\b", " ", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"\s+", " ", cleaned).strip(" .,-")
    if not cleaned:
        return "Transaction"
    return cleaned[0].upper() + cleaned[1:][:120]


def _category_for(text: str, kind: str) -> str | None:
    lower = text.lower()
    if kind == "income":
        if "salary" in lower:
            return "Salary"
        if "software" in lower or "coding" in lower or "development" in lower:
            return "Software"
        if "client" in lower or "freelance" in lower:
            return "Freelance"
        if "gift" in lower or "birthday" in lower:
            return "Gifts"
        if "business" in lower or "project" in lower:
            return "Business"
    for hint, category in CATEGORY_HINTS:
        if hint in lower:
            if kind == "income" and category not in {"Salary", "Freelance", "Software", "Gifts", "Family", "Business"}:
                continue
            return category
    if kind == "income":
        return "Other"
    return "Other"


def _account_named(text: str, accounts: list[dict[str, Any]]) -> str | None:
    lower = text.lower()
    for account in sorted(accounts, key=lambda a: len(a["name"]), reverse=True):
        name = account["name"]
        if re.search(rf"\b{re.escape(name.lower())}\b", lower):
            return name
    return None


def looks_like_transaction(text: str) -> bool:
    lower = (text or "").lower()
    has_verb = any(re.search(rf"\b{verb}\b", lower) for verb in (
        EXPENSE_VERBS, INCOME_VERBS, TRANSFER_VERBS, REFUND_WORDS,
    ))
    if not has_verb:
        return False
    if parse_amount(text) is not None or "refund" in lower:
        return True
    # A clear transaction opener with no amount still deserves a clarification.
    return bool(
        re.match(r"^(spent|paid|bought|purchased|received|earned|transferred|refunded)\b", lower)
        and len(lower.split()) >= 3
        and not lower.rstrip().endswith("?")
    )


def parse(text: str, accounts: list[dict[str, Any]], tz_name: str = "Asia/Kolkata",
          now: date | None = None) -> ParsedTransaction | None:
    raw = (text or "").strip()
    lower = raw.lower()
    if not raw:
        return None
    base = now or today_local(tz_name)

    is_transfer = bool(re.search(rf"\b({TRANSFER_VERBS})\b", lower))
    is_refund = bool(re.search(rf"\b({REFUND_WORDS})\b", lower))
    is_income = bool(re.search(rf"\b({INCOME_VERBS})\b", lower))
    is_expense = bool(re.search(rf"\b({EXPENSE_VERBS})\b", lower))
    if not any((is_transfer, is_refund, is_income, is_expense)):
        return None

    amount = _keyword_amount(raw)
    if amount is None:
        amount = parse_amount(raw)
    kind = "transfer" if is_transfer else "refund" if is_refund else "income" if is_income else "expense"
    parsed = ParsedTransaction(type=kind, amount=amount, when=parse_date(raw, tz_name, base),
                               currency=fx.detect(raw))
    parsed.time = _time_text(raw)

    if amount is None:
        parsed.missing.append("amount")

    if is_transfer:
        source_text = ""
        from_match = re.search(
            r"\bfrom\s+(?:my\s+|the\s+|our\s+)?([a-z0-9 ]{2,50})", lower
        )
        if from_match:
            source_text = re.split(r"\bto\b|[.,;]", from_match.group(1))[0].strip()
        target_text = ""
        to_match = re.search(
            r"\bto\s+(?:my\s+|the\s+|our\s+)?([a-z0-9 ]{2,50})", lower
        )
        if to_match:
            target_text = re.split(r"\bfrom\b|[.,;]", to_match.group(1))[0].strip()

        for account in sorted(accounts, key=lambda a: len(a["name"]), reverse=True):
            if account["name"].lower() in target_text:
                parsed.to_account = account["name"]
                break
        if not parsed.to_account and target_text:
            parsed.to_account = target_text.title()

        if source_text:
            for account in sorted(accounts, key=lambda a: len(a["name"]), reverse=True):
                if account["name"].lower() in source_text:
                    parsed.account = account["name"]
                    break
            if not parsed.account:
                parsed.account = source_text.title()
        if not parsed.account:
            parsed.missing.append("from_account")
        if not parsed.to_account:
            parsed.missing.append("to_account")
        parsed.description = f"Transfer to {parsed.to_account or 'account'}"
    else:
        parsed.account = _account_named(raw, accounts)
        parsed.description = _clean_description(raw)
        parsed.category = _category_for(raw, kind)
        merchant = re.search(r"\bat\s+([a-z0-9][a-z0-9 &.'-]{1,40})", lower)
        if merchant:
            parsed.merchant = merchant.group(1).strip().title()
    if parsed.description and len(parsed.description) < 2:
        parsed.description = "Transaction"
    return parsed


def _time_text(text: str) -> str | None:
    parsed = parse_time(text)
    if not parsed:
        return None
    return f"{parsed[0]:02d}:{parsed[1]:02d}"
