"""Deterministic end-to-end agent flows (no network)."""

from __future__ import annotations

import asyncio
from decimal import Decimal

from app.agent import FinoraAgent
from app.dates import month_period, today_local


def run(coro):
    return asyncio.run(coro)


def test_record_expense_income_and_balance(agent: FinoraAgent, db):
    reply = run(agent.handle(4242, "Spent 250 on groceries yesterday"))
    assert "Expense recorded" in reply.text
    assert "₹250" in reply.text
    reply = run(agent.handle(4242, "Received 5000 from my client"))
    assert "Income recorded" in reply.text
    rows = db.list_transactions()
    assert len(rows) == 2
    balance = run(agent.handle(4242, "show my account balances"))
    assert "Cash" in balance.text
    assert "₹4,750" in balance.text


def test_foreign_currency_is_converted_to_inr(agent: FinoraAgent, db):
    reply = run(agent.handle(4242, "Spent 20 dollars on coffee today"))
    assert "Expense recorded" in reply.text
    row = db.list_transactions()[0]
    assert Decimal(str(row["amount"])) == Decimal("1760.00")
    assert row["description"].startswith("USD 20 at 88.00")


def test_text_table_report(agent: FinoraAgent):
    run(agent.handle(4242, "Spent 250 on groceries today"))
    reply = run(agent.handle(4242, "Show this month in a table"))
    assert reply.parse_mode == "HTML"
    assert "<pre>" in reply.text
    assert "Savings rate" in reply.text


def test_transfer_clarification_then_record(agent: FinoraAgent, db):
    run(agent.handle(4242, "Create an account called Bank Account"))
    reply = run(agent.handle(4242, "Transferred 1000 to my bank account"))
    assert "Which account did the money leave" in reply.text
    reply = run(agent.handle(4242, "Cash"))
    assert "Transfer recorded" in reply.text
    balances = {row["name"]: row["balance"] for row in db.balances()}
    assert balances["Cash"] == Decimal("-1000.00")
    assert balances["Bank Account"] == Decimal("1000.00")


def test_missing_amount_is_asked_and_merged(agent: FinoraAgent, db):
    reply = run(agent.handle(4242, "Spent on groceries"))
    assert "how much" in reply.text.lower()
    reply = run(agent.handle(4242, "250"))
    assert "Expense recorded" in reply.text
    row = db.last_transaction()
    assert row["amount"] == "250.00"


def test_duplicate_flow_and_undo_callback(agent: FinoraAgent, db):
    run(agent.handle(4242, "Paid 80 for lunch"))
    reply = run(agent.handle(4242, "Paid 80 for lunch"))
    assert "duplicate" in reply.text.lower()
    assert reply.actions
    run(agent.handle(4242, "yes"))
    assert len(db.list_transactions()) == 2  # original plus the confirmed duplicate
    # The callback undo removes only the latest transaction.
    reply = run(agent.callback(4242, "undo:last"))
    assert "Undone" in reply.text


def test_budget_and_goal_flows(agent: FinoraAgent, db):
    reply = run(agent.handle(4242, "Set my food budget to ₹2000 this month"))
    assert "Food budget set" in reply.text
    run(agent.handle(4242, "Spent 500 on food"))
    dashboard = run(agent.handle(4242, "What's my food budget?"))
    assert "Food" in dashboard.text and "2,000" in dashboard.text
    reply = run(agent.handle(4242, "Create a savings goal for a laptop"))
    assert "target amount" in reply.text.lower()
    reply = run(agent.handle(4242, "20000"))
    assert "Goal created" in reply.text
    reply = run(agent.handle(4242, "Add 5000 to my laptop goal"))
    assert "5,000" in reply.text
    goals = run(agent.handle(4242, "show my goals"))
    assert "Laptop" in goals.text
    # Tracking a goal never changes a real account balance.
    assert db.total_balance() == Decimal("-500.00")


def test_reports_and_help_are_local(agent: FinoraAgent):
    run(agent.handle(4242, "Spent 250 on groceries today"))
    report = run(agent.handle(4242, "Give me my monthly report"))
    assert "MONTHLY REPORT" in report.text.upper()
    assert "₹250" in report.text
    help_reply = run(agent.handle(4242, "help"))
    assert "Finora" in help_reply.text
    greeting = run(agent.handle(4242, "hello"))
    assert "tracking" in greeting.text.lower()


def test_delete_confirmation_callback(agent: FinoraAgent, db):
    run(agent.handle(4242, "Paid 80 for lunch"))
    txn = db.last_transaction()
    reply = run(agent.handle(4242, f"delete transaction #{txn['id']}"))
    assert "Delete" in reply.text
    reply = run(agent.callback(4242, f"del:yes:{txn['id']}"))
    assert "Deleted" in reply.text
    assert db.get_transaction(txn["id"]) is None


def test_missing_deepseek_does_not_break_chat(agent: FinoraAgent):
    reply = run(agent.handle(4242, "How should I save money?"))
    assert "DEEPSEEK_API_KEY" in reply.text


def test_file_export_through_agent(agent: FinoraAgent):
    run(agent.handle(4242, "Spent 250 on groceries today"))
    today = today_local("Asia/Kolkata")
    reply = run(agent.export(month_period(today.year, today.month), "csv", "transactions"))
    assert reply.file is not None
    assert reply.file.path.exists()
    assert reply.file.path.suffix == ".csv"
