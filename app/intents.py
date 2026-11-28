"""Rule-based intent routing. Fast, free and predictable; AI handles the rest."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any

from .dates import Period, resolve_period, today_local
from .money import parse_amount
from .parser import looks_like_transaction


@dataclass
class Intent:
    name: str
    period: Period | None = None
    value: str | None = None
    amount: Decimal | None = None
    payload: dict[str, Any] = field(default_factory=dict)


REPORT_WORDS = re.compile(
    r"\b(report|summary|summarise|summarize|overview|breakdown|how much|spending|spent|"
    r"expenses|income|earned|analyse|analyze|compare|tables?|tabular)\b",
    re.IGNORECASE,
)
ADVICE_WORDS = re.compile(
    r"\b(how should i|how can i|how do i|help me|plan|advice|advise|reduce|save|"
    r"budget strategy|habits|manage my money|divide my income|where am i wasting|"
    r"am i spending too much|financial education|emergency fund)\b",
    re.IGNORECASE,
)
FILE_FORMATS = [
    (r"\bpdf\b", "pdf"),
    (r"\bcsv\b", "csv"),
    (r"\b(xlsx|xls|excel|spreadsheet)\b", "xlsx"),
    (r"\b(docx|word document|word file|document)\b", "docx"),
    (r"\b(markdown|\.md)\b", "md"),
    (r"\btxt\b", "txt"),
]


def _fmt(text: str) -> str | None:
    lower = text.lower()
    for pattern, fmt in FILE_FORMATS:
        if re.search(pattern, lower):
            return fmt
    return None


def classify(text: str, tz_name: str, accounts: list[dict[str, Any]]) -> Intent:
    raw = (text or "").strip()
    lower = raw.lower()

    if re.search(r"\b(undo|revert)\b.*\b(last|recent|previous)\b|\bundo\b", lower):
        return Intent("undo")
    if re.search(r"\b(delete|remove)\s+(?:the\s+)?(?:last|recent)\s+transaction\b", lower):
        return Intent("undo")
    id_match = re.search(r"\b(?:delete|remove)\s+(?:transaction\s+)?#?(\d{1,8})\b", lower)
    if id_match:
        return Intent("delete_txn", payload={"id": int(id_match.group(1))})
    edit = re.search(r"\b(?:change|set)\s+(?:the\s+)?(?:last\s+transaction(?:'s)?\s+)?category\s+(?:of\s+(?:the\s+)?last\s+transaction\s+)?to\s+(.+)$", lower)
    if edit:
        return Intent("edit_last", payload={"field": "category", "value": edit.group(1).strip(" .")})
    note = re.search(r"\badd\s+(?:a\s+)?note\s+(?:to\s+(?:the\s+)?last\s+transaction\s+)?[:,-]?\s*(.+)$", lower)
    if note:
        return Intent("edit_last", payload={"field": "note", "value": note.group(1).strip(" .")})

    # File generation wins over report wording ("create a PDF of November").
    fmt = _fmt(raw)
    if fmt and re.search(r"\b(create|generate|export|send|make|download|give|want)\b", lower):
        period = resolve_period(raw, tz_name, default="month")
        is_report = fmt in {"pdf", "docx", "md", "txt"} and (
            "transaction" not in lower or "report" in lower
        )
        return Intent(
            "file",
            period=period,
            payload={"format": fmt, "kind": "report" if is_report else "transactions",
                     "style": _style(lower)},
        )

    if re.search(r"\bbudget", lower):
        if re.search(r"\b(set|create|make|update|assign|give)\b", lower) and parse_amount(raw):
            month = resolve_period(raw, tz_name, default="month")
            category = _budget_category(raw)
            return Intent("set_budget", amount=parse_amount(raw), value=category,
                          payload={"month": month.start.strftime("%Y-%m")})
        category = _budget_category(raw)
        return Intent("show_budget", value=category)

    if re.search(r"\bsavings?\s+goal|\bgoals?\b|\bsaved\b|\bsaving\b", lower):
        contribute = re.search(r"\b(?:add|put|contribute|move|saved?)s?\s+(?:₹|rs\.?)?\s*"
                               r"(\d[\d,]*(?:\.\d{1,2})?)\s*(?:to|towards?|into|in)\s+(?:my\s+)?(.+?)\s+goal\b", lower)
        if contribute:
            amount = parse_amount(contribute.group(1))
            return Intent("goal_contribute", amount=amount, value=contribute.group(2))
        if re.search(r"\b(set|create|make|start|add)\b", lower):
            amount = parse_amount(raw)
            name = _goal_name(raw)
            return Intent("goal_create", amount=amount, value=name)
        return Intent("show_goals")

    if re.search(r"\b(create|add|make)\b.*\baccount\b", lower):
        match = re.search(r"\baccount\b.*?\b(?:called|named)\s+(.+)$", raw, re.IGNORECASE)
        name = (match.group(1) if match else _after(raw, r"account")).strip(" .")
        name = name.title() if name.islower() else name
        return Intent("create_account", value=name, payload={"kind": _account_kind(lower)})
    if re.search(r"\bopening\s+balance\b", lower) and parse_amount(raw):
        account = _account_after(raw, accounts, ("opening balance", "balance"))
        return Intent("set_opening", amount=parse_amount(raw), value=account)
    if re.search(r"\b(set|update|change|make)\b.*\bbalance\b.*\b(?:to|at)\b", lower) and parse_amount(raw):
        account = _account_after(raw, accounts, ("balance",))
        return Intent("set_opening", amount=parse_amount(raw), value=account)

    if looks_like_transaction(raw):
        return Intent("transaction")

    if re.search(r"\b(transactions?|history)\b", lower):
        search = None
        match = re.search(r"\b(?:for|about|with)\s+(.+)$", lower)
        if match and not re.search(r"\b(this|last|today|yesterday|week|month)\b", match.group(1)):
            search = match.group(1).strip(" .")
        period = resolve_period(raw, tz_name, default="month") if re.search(
            r"\b(today|yesterday|week|month|\d{4})\b", lower
        ) else None
        return Intent("transactions", period=period, value=search)

    if re.search(r"\b(balances?|accounts?)\b", lower) or re.search(
        r"\bhow much money do i have\b|\bwhat'?s? in my\b|\bhow much is in my\b", lower
    ):
        named = _account_after(raw, accounts, ("in", "account", "balance"))
        if named and re.search(r"\b(what'?s? in|how much is in|balance of|balance in)\b", lower):
            return Intent("account_balance", value=named)
        return Intent("balances")

    if ADVICE_WORDS.search(lower):
        return Intent("advice")

    if REPORT_WORDS.search(lower):
        period = resolve_period(raw, tz_name, default="month")
        table = bool(re.search(r"\btables?\b|\btabular\b", lower))
        return Intent("report", period=period, payload={"table": table})

    return Intent("chat")


def _style(lower: str) -> str:
    if re.search(r"\b(?:only|just)\s+tables?\b|\btables?\s+only\b|\bno\s+(?:text|prose|charts?)\b"
                 r"|\bless\s+text\b|\bnot?\s+(?:a\s+)?lot\s+of\s+text\b", lower):
        return "tables"
    if re.search(r"\b(colou?rful|colou?red|vibrant|bright)\b", lower):
        return "color"
    if re.search(r"\b(minimal|plain|simple|clean)\b", lower):
        return "minimal"
    return "standard"


def _after(text: str, marker: str) -> str:
    match = re.search(rf"\b{marker}\b\s*(?:called|named|to|:)?\s*(.*)$", text, re.IGNORECASE)
    return match.group(1).strip() if match and match.group(1) else ""


def _account_after(text: str, accounts: list[dict[str, Any]], markers: tuple[str, ...]) -> str | None:
    lower = text.lower()
    for account in sorted(accounts, key=lambda a: len(a["name"]), reverse=True):
        if re.search(rf"\b{re.escape(account['name'].lower())}\b", lower):
            return account["name"]
    for marker in markers:
        match = re.search(rf"\b{marker}\s+(?:in\s+|of\s+)?(?:my\s+)?([a-z0-9 ]{{2,30}})", lower)
        if match:
            candidate = match.group(1)
            candidate = re.split(r"\b(?:is|to|balance|account|today|now)\b", candidate)[0].strip()
            if candidate:
                return candidate.title()
    return None


def _budget_category(text: str) -> str | None:
    lower = text.lower()
    match = re.search(r"\b(?:my\s+)?([a-z]+)\s+budget\b", lower)
    if match:
        return match.group(1).title()
    match = re.search(r"\bbudget\s+(?:for|on)\s+([a-z]+)\b", lower)
    if match:
        return match.group(1).title()
    return None


def _goal_name(text: str) -> str:
    match = re.search(r"\bgoal\s+(?:for|to buy|of)\s+(?:a\s+|an\s+|my\s+)?(.+?)(?:\s+(?:of|at|for)\s+[₹\d]|$)", text, re.IGNORECASE)
    if match:
        name = match.group(1).strip(" .")[:80].title()
        if name and not re.fullmatch(r"[\d,.]+", name):
            return name
    if re.search(r"\bmonthly\b", text.lower()):
        return "Monthly savings"
    return "Savings goal"


def _account_kind(text: str) -> str:
    for kind in ("savings", "bank", "cash", "wallet", "credit"):
        if kind in text:
            return kind
    return "other"
