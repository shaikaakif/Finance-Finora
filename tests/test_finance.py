"""Financial integrity: balances, transfers, refunds, audit, edits and reports."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

from app.dates import month_period
from app.parser import ParsedTransaction
from app.reports import build, daily_text, period_text
from app.service import FinanceService


def _cat(db, name):
    return int(db.get_category(name)["id"])


def _acct(db, name):
    return int(db.get_account(name)["id"])


def test_balances_include_refunds_adjustments_and_transfers(db):
    cash = _acct(db, "Cash")
    db.create_account("Bank Account", "bank")
    bank = _acct(db, "Bank Account")
    db.add_transaction("expense", "250", "Groceries", cash, _cat(db, "Groceries"),
                       occurred_on=date(2026, 11, 2))
    db.add_transaction("income", "5000", "Client payment", cash, _cat(db, "Freelance"),
                       occurred_on=date(2026, 11, 2))
    db.add_transaction("refund", "100", "Returned item", cash, _cat(db, "Refunds"),
                       occurred_on=date(2026, 11, 3))
    db.add_transaction("adjustment", "50", "Opening correction", cash,
                       occurred_on=date(2026, 11, 3), signed_amount=Decimal("50"))
    db.add_transaction("transfer", "300", "Transfer to Bank Account", cash,
                       to_account_id=bank, occurred_on=date(2026, 11, 4))
    balances = {row["name"]: row["balance"] for row in db.balances()}
    assert balances["Cash"] == Decimal("4600.00")
    assert balances["Bank Account"] == Decimal("300.00")
    assert db.total_balance() == Decimal("4900.00")


def test_transfers_never_count_as_income_or_expense(db):
    cash = _acct(db, "Cash")
    db.create_account("Bank Account", "bank")
    bank = _acct(db, "Bank Account")
    db.add_transaction("income", "1000", "Salary", cash, _cat(db, "Salary"),
                       occurred_on=date(2026, 11, 1))
    db.add_transaction("expense", "200", "Food", cash, _cat(db, "Food"),
                       occurred_on=date(2026, 11, 1))
    db.add_transaction("transfer", "500", "Move to bank", cash, to_account_id=bank,
                       occurred_on=date(2026, 11, 1))
    report = build(db, month_period(2026, 11))
    assert report.income == Decimal("1000.00")
    assert report.expenses == Decimal("200.00")
    assert report.net_expense == Decimal("200.00")
    assert report.transfers == Decimal("500.00")
    assert report.net == Decimal("800.00")
    text = period_text(db, month_period(2026, 11), "INR", "November 2026 report")
    assert "Transfer" not in text.split("Account balances")[0]
    assert "₹800" in text


def test_refund_reduces_net_spending(db):
    cash = _acct(db, "Cash")
    db.add_transaction("expense", "500", "Shoes", cash, _cat(db, "Shopping"),
                       occurred_on=date(2026, 11, 5))
    db.add_transaction("refund", "200", "Shoes returned", cash, _cat(db, "Refunds"),
                       occurred_on=date(2026, 11, 6))
    report = build(db, month_period(2026, 11))
    assert report.expenses == Decimal("500.00")
    assert report.refunds == Decimal("200.00")
    assert report.net_expense == Decimal("300.00")
    # Unlinked refunds are tracked separately; the gross category total stays truthful.
    assert report.by_category["Shopping"] == Decimal("500.00")


def test_edit_and_delete_keep_an_audit_trail(db):
    cash = _acct(db, "Cash")
    txn_id = db.add_transaction("expense", "100", "Lunch", cash, _cat(db, "Food"),
                                occurred_on=date(2026, 11, 7))
    assert db.update_transaction(txn_id, {"amount": "125.00", "notes": "corrected"})
    assert db.update_transaction(txn_id, {"category_id": _cat(db, "Groceries")})
    assert db.get_transaction(txn_id)["amount"] == "125.00"
    assert db.delete_transaction(txn_id)
    assert db.get_transaction(txn_id) is None
    rows = db.conn.execute(
        "SELECT action FROM transaction_audit WHERE transaction_id=? ORDER BY id", (txn_id,)
    ).fetchall()
    actions = [row["action"] for row in rows]
    assert "created" in actions and "updated" in actions
    assert any(action.startswith("deleted") for action in actions)


def test_duplicate_detection_and_confirmation(service: FinanceService, db):
    parsed = ParsedTransaction(type="expense", amount=Decimal("250"), description="Groceries",
                               category="Groceries", account="Cash", when=date(2026, 11, 2))
    first = service.record(parsed)
    assert first.txn_id and not first.needs_confirmation
    second = service.record(parsed)
    assert second.needs_confirmation and second.txn_id is None
    assert second.duplicate_of == first.txn_id
    forced = service.record(parsed, allow_duplicate=True)
    assert forced.txn_id is not None


def test_account_reconciliation_records_adjustment(db):
    cash = _acct(db, "Cash")
    db.add_transaction("expense", "200", "Petrol", cash, _cat(db, "Transport"),
                       occurred_on=date(2026, 11, 8))
    txn = db.reconcile_account(cash, Decimal("900"), "counted wallet")
    assert txn is not None
    assert db.account_balance(cash) == Decimal("900.00")
    assert db.get_transaction(txn)["type"] == "adjustment"


def test_daily_report_is_deterministic(db):
    cash = _acct(db, "Cash")
    db.add_transaction("expense", "250", "Groceries", cash, _cat(db, "Groceries"),
                       occurred_on=date(2026, 11, 9))
    first = daily_text(db, "INR", "2026-11-09", "Asia/Kolkata")
    second = daily_text(db, "INR", "2026-11-09", "Asia/Kolkata")
    assert first == second
    assert "₹250" in first
    empty = daily_text(db, "INR", "2026-11-10", "Asia/Kolkata")
    assert "No transactions" in empty
