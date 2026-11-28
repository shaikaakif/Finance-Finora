"""Deterministic transaction parsing tests."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

from app.dates import today_local
from app.intents import classify
from app.parser import looks_like_transaction, parse

ACCOUNTS = [
    {"id": 1, "name": "Cash"},
    {"id": 2, "name": "Bank Account"},
]


def test_expense_with_relative_date_and_category():
    today = date(2026, 11, 28)
    parsed = parse("Spent 300 yesterday on groceries", ACCOUNTS, now=today)
    assert parsed is not None
    assert parsed.type == "expense"
    assert parsed.amount == Decimal("300.00")
    assert parsed.category == "Groceries"
    assert parsed.when == date(2026, 11, 27)


def test_foreign_currency_and_debt_phrasing():
    parsed = parse("Spent 20 dollars on coffee today", ACCOUNTS)
    assert parsed is not None and parsed.currency == "USD"
    assert parse("Spent 200 rupees on tea", ACCOUNTS).currency == "INR"
    debt = parse("I debt 2000 today", ACCOUNTS)
    assert debt is not None and debt.type == "expense"
    assert debt.amount == Decimal("2000.00")


def test_pdf_style_from_natural_language():
    plain = classify("Create a colourful PDF report for this month", "Asia/Kolkata", ACCOUNTS)
    assert plain.name == "file" and plain.payload["style"] == "color"
    tables = classify("Make a PDF with only tables and less text", "Asia/Kolkata", ACCOUNTS)
    assert tables.payload["style"] == "tables"
    assert classify("Show this month in a table", "Asia/Kolkata", ACCOUNTS).payload["table"] is True


def test_income_and_salary_categories():
    parsed = parse("Received 5000 from my client", ACCOUNTS)
    assert parsed is not None and parsed.type == "income"
    assert parsed.category == "Freelance"
    earned = parse("Earned 8500 from software development", ACCOUNTS)
    assert earned is not None and earned.category == "Software"


def test_amount_suffix_and_time():
    parsed = parse("Paid 1.5k for internet at 8pm", ACCOUNTS)
    assert parsed is not None and parsed.amount == Decimal("1500.00")
    assert parsed.category == "Bills"
    assert parsed.time == "20:00"


def test_transfer_source_and_target_are_strict():
    parsed = parse("Transferred 1000 from cash to my bank account", ACCOUNTS)
    assert parsed is not None and parsed.type == "transfer"
    assert parsed.account == "Cash"
    assert parsed.to_account == "Bank Account"
    assert parsed.missing == []
    missing = parse("Transferred 500 to my bank account", ACCOUNTS)
    assert missing is not None
    assert "from_account" in missing.missing


def test_refund_is_not_income():
    parsed = parse("Refund of 450 from Amazon", ACCOUNTS)
    assert parsed is not None
    assert parsed.type == "refund"


def test_non_transaction_text_is_not_parsed():
    assert classify("How much did I spend this month?", "Asia/Kolkata", ACCOUNTS).name == "report"
    assert not looks_like_transaction("Give me advice about saving")
    assert looks_like_transaction("Paid 80 for lunch")


def test_unknown_account_stays_unknown_for_transfers():
    parsed = parse("Transferred 200 from cash to wallet", ACCOUNTS)
    assert parsed is not None
    assert parsed.to_account == "Wallet"
    assert "to_account" not in parsed.missing  # inferred name, validated later by the service


def test_advice_and_monthly_goal_classification():
    assert classify("How much should I save?", "Asia/Kolkata", ACCOUNTS).name == "advice"
    assert classify("How can I reduce unnecessary spending?", "Asia/Kolkata", ACCOUNTS).name == "advice"
    goal = classify("Set a monthly savings goal of 3000", "Asia/Kolkata", ACCOUNTS)
    assert goal.name == "goal_create"
    assert goal.value == "Monthly savings"
    assert goal.amount == 3000
    assert classify("How much did I spend this week?", "Asia/Kolkata", ACCOUNTS).name == "report"
