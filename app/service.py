"""Finance operations and Telegram-ready deterministic responses."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from typing import Any

from .dates import Period, month_period, resolve_period, today_local
from .db import Database
from .money import fmt, money, pct
from .parser import ParsedTransaction
from .reports import build, context_block

TYPE_LABEL = {
    "expense": "Expense",
    "income": "Income",
    "transfer": "Transfer",
    "refund": "Refund",
    "adjustment": "Adjustment",
}
TYPE_ICON = {
    "expense": "🧾",
    "income": "💰",
    "transfer": "🔁",
    "refund": "↩️",
    "adjustment": "⚖️",
}


def friendly_date(value: str | date | None, tz_name: str) -> str:
    if not value:
        return "Today"
    day = date.fromisoformat(str(value)[:10])
    today = today_local(tz_name)
    if day == today:
        return "Today"
    if day == today.fromordinal(today.toordinal() - 1):
        return "Yesterday"
    return day.strftime("%d %b %Y")


@dataclass
class ActionResult:
    text: str
    txn_id: int | None = None
    needs_confirmation: bool = False
    duplicate_of: int | None = None


class FinanceService:
    def __init__(self, db: Database, currency: str = "INR", tz_name: str = "Asia/Kolkata",
                 default_account: str = "Cash"):
        self.db = db
        self.currency = currency
        self.tz = tz_name
        self.default_account = default_account

    # ------------------------------------------------------------- accounts
    def balances_text(self) -> str:
        balances = self.db.balances()
        if not balances:
            return "No accounts yet. Create one with: Create an account called Cash."
        lines = ["💳 Account balances", ""]
        total = Decimal("0.00")
        for account in balances:
            total += account["balance"]
            lines.append(f"• {account['name']} ({account['type']}): {fmt(account['balance'], self.currency)}")
        lines += ["", f"Total: {fmt(total, self.currency)}"]
        return "\n".join(lines)

    def account_text(self, name: str) -> str:
        account = self.db.resolve_account(name, "")
        if not account or name.strip().lower() not in account["name"].lower() and \
                account["name"].lower() not in name.strip().lower():
            return f"I don't have an account named {name}. Use /accounts to see them."
        balance = self.db.account_balance(int(account["id"]))
        return (
            f"💳 {account['name']} · {account['type']}\n\n"
            f"Balance: {fmt(balance, self.currency)}"
        )

    def create_account(self, name: str, kind: str = "cash", opening: Decimal | None = None) -> str:
        try:
            self.db.create_account(name, kind, self.currency, opening or Decimal("0"))
        except ValueError as exc:
            return f"⚠️ {exc}"
        suffix = f" with {fmt(opening, self.currency)} opening balance" if opening else ""
        return f"✅ Account {name.title()} created{suffix}."

    def set_opening(self, account_name: str | None, amount: Decimal) -> str:
        account = self.db.resolve_account(account_name, self.default_account)
        current = self.db.account_balance(int(account["id"]))
        delta = amount - current
        if delta == 0:
            return f"💳 {account['name']} already has {fmt(amount, self.currency)}."
        self.db.add_transaction(
            "adjustment", abs(delta), "Opening balance correction",
            account_id=int(account["id"]), notes="Manual opening balance correction",
            occurred_on=today_local(self.tz), signed_amount=delta,
        )
        return (
            f"✅ {account['name']} balance set to {fmt(amount, self.currency)}.\n"
            f"The difference of {fmt(abs(delta), self.currency)} was recorded as an adjustment."
        )

    # --------------------------------------------------------- transactions
    def _category_id(self, name: str | None, kind: str) -> int | None:
        if not name:
            return None
        category = self.db.get_category(name)
        if category:
            if category["kind"] != kind and kind in ("expense", "income"):
                return self.db.get_category("Other")["id"] if self.db.get_category("Other") else None
            return int(category["id"])
        fallback = self.db.get_category("Other")
        return int(fallback["id"]) if fallback else None

    def record(self, parsed: ParsedTransaction, note: str | None = None,
               allow_duplicate: bool = False) -> ActionResult:
        if not parsed.amount or parsed.amount <= 0:
            return ActionResult("I need the amount to record this. How much was it?")
        account = self.db.resolve_account(parsed.account, self.default_account)
        to_account = None
        if parsed.type == "transfer":
            source = self.db.get_account(parsed.account) if parsed.account else None
            if not source:
                options = ", ".join(a["name"] for a in self.db.get_accounts())
                return ActionResult(
                    f"Which account did the money leave? Available accounts: {options}."
                )
            account = source
            target = self.db.get_account(parsed.to_account) if parsed.to_account else None
            if not target:
                options = ", ".join(a["name"] for a in self.db.get_accounts())
                return ActionResult(
                    f"Which account did you transfer to? Available accounts: {options}."
                )
            if int(target["id"]) == int(account["id"]):
                return ActionResult("Choose two different accounts for a transfer.")
            to_account = int(target["id"])
        kind = parsed.type
        category_id = self._category_id(parsed.category, "income" if kind in ("income", "refund") else "expense")
        occurred = parsed.when or today_local(self.tz)
        if not allow_duplicate and kind != "transfer":
            duplicate = self.db.find_duplicate(
                kind, parsed.amount, int(account["id"]), parsed.description, occurred.isoformat()
            )
            if duplicate:
                return ActionResult(
                    f"⚠️ This looks like a duplicate of transaction #{duplicate['id']} "
                    f"({fmt(duplicate['amount'], self.currency)} · {duplicate['description']}).\n"
                    "Record it anyway?",
                    needs_confirmation=True,
                    duplicate_of=int(duplicate["id"]),
                )
        try:
            txn_id = self.db.add_transaction(
                kind, parsed.amount, parsed.description or KIND_DEFAULT.get(kind, "Transaction"),
                account_id=int(account["id"]), category_id=category_id,
                occurred_on=occurred, occurred_time=parsed.time,
                to_account_id=to_account, merchant=parsed.merchant, notes=note,
            )
        except ValueError as exc:
            return ActionResult(f"⚠️ {exc}")
        return ActionResult(self.confirmation(txn_id), txn_id=txn_id)

    def confirmation(self, txn_id: int) -> str:
        row = self.db.get_transaction(txn_id)
        if not row:
            return "Transaction recorded."
        icon = TYPE_ICON.get(row["type"], "🧾")
        label = TYPE_LABEL.get(row["type"], "Transaction")
        category = row.get("category") or "Uncategorised"
        account = row.get("account") or "Account"
        lines = [
            f"{icon} {label} recorded",
            "",
            f"{fmt(row['amount'], self.currency)} · {row['description']}",
        ]
        if row["type"] != "transfer":
            lines.append(f"🏷️ {category}")
        lines.append(f"📅 {friendly_date(row['occurred_at'], self.tz)}")
        if row["type"] == "transfer":
            lines.append(f"💳 {account} → {row.get('to_account') or 'account'}")
        else:
            lines.append(f"💳 {account}")
        budget_note = self.budget_alert(row)
        if budget_note:
            lines += ["", budget_note]
        return "\n".join(lines)

    def budget_alert(self, txn: dict[str, Any]) -> str | None:
        if txn["type"] != "expense" or not txn.get("category_id"):
            return None
        month = str(txn["occurred_at"])[:7]
        budgets = {int(b["category_id"]): b for b in self.db.get_budgets(month)}
        budget = budgets.get(int(txn["category_id"]))
        if not budget:
            return None
        year, month_num = month.split("-")
        data = build(self.db, month_period(int(year), int(month_num)))
        spent = data.by_category.get(budget["category"], Decimal("0"))
        limit = money(budget["amount"])
        if limit <= 0:
            return None
        ratio = spent / limit
        if ratio >= 1:
            return f"⚠️ {budget['category']} budget exceeded: {fmt(spent, self.currency)} of {fmt(limit, self.currency)}."
        if ratio >= 0.8:
            return f"👀 {budget['category']} budget at {pct(spent, limit)}: {fmt(spent, self.currency)} of {fmt(limit, self.currency)}."
        return None

    def undo_last(self) -> str:
        row = self.db.last_transaction()
        if not row:
            return "There is no transaction to undo."
        self.db.delete_transaction(int(row["id"]), "undo last")
        return (
            f"↩️ Undone: {fmt(row['amount'], self.currency)} · {row['description']}.\n"
            "Balances and reports are updated."
        )

    def delete_transaction(self, txn_id: int) -> str:
        row = self.db.get_transaction(txn_id)
        if not row:
            return f"I couldn't find transaction #{txn_id}."
        self.db.delete_transaction(txn_id, "user deletion")
        return f"🗑️ Deleted #{txn_id}: {fmt(row['amount'], self.currency)} · {row['description']}."

    def edit_last(self, field: str, value: str) -> str:
        row = self.db.last_transaction()
        if not row:
            return "There is no transaction to edit."
        if field == "category":
            category = self.db.get_category(value)
            if not category:
                names = ", ".join(c["name"] for c in self.db.get_categories())
                return f"Category {value} isn't configured. Choose one: {names}."
            self.db.update_transaction(int(row["id"]), {"category_id": int(category["id"])})
            return f"✅ #{row['id']} category changed to {category['name']}."
        if field == "note":
            self.db.update_transaction(int(row["id"]), {"notes": value[:1000]})
            return f"✅ Note added to #{row['id']}."
        if field == "amount":
            from .money import parse_amount
            amount = parse_amount(value)
            if not amount:
                return "That amount doesn't look valid."
            self.db.update_transaction(int(row["id"]), {"amount": str(amount)})
            return f"✅ #{row['id']} amount changed to {fmt(amount, self.currency)}."
        return "I can edit the last transaction's category, amount or note."

    def transactions_text(self, period: Period | None = None, search: str | None = None,
                          limit: int = 15) -> str:
        rows = self.db.list_transactions(
            period.start if period else None, period.end if period else None,
            search=search, limit=limit,
        )
        if not rows:
            return "No transactions found for that range."
        lines = ["🧾 Transactions", ""]
        for row in rows:
            icon = TYPE_ICON.get(row["type"], "•")
            category = f" · {row['category']}" if row.get("category") else ""
            lines.append(
                f"{icon} {str(row['occurred_at'])[:10]} · {fmt(row['amount'], self.currency)} "
                f"· {row['description']}{category}"
            )
        if len(rows) >= limit:
            lines.append(f"\nShowing the latest {limit}. Narrow it with a date or search term.")
        return "\n".join(lines)

    # --------------------------------------------------------------- budgets
    def budget_text(self, month: str | None = None, category: str | None = None) -> str:
        month = month or today_local(self.tz).strftime("%Y-%m")
        budgets = self.db.get_budgets(month)
        if category:
            budgets = [b for b in budgets if b["category"].lower() == category.lower()]
        if not budgets:
            label = f"for {category}" if category else f"for {month}"
            return f"No budget {label}. Set one like: Set my food budget to ₹2000 this month."
        data = build(self.db, month_period(int(month[:4]), int(month[5:7])))
        lines = [f"🎯 Budgets · {month}", ""]
        for budget in budgets:
            spent = data.by_category.get(budget["category"], Decimal("0"))
            limit = money(budget["amount"])
            remaining = limit - spent
            state = "✅" if remaining >= 0 else "⚠️"
            lines.append(
                f"{state} {budget['category']}: {fmt(spent, self.currency)} of "
                f"{fmt(limit, self.currency)} · {pct(spent, limit)}"
            )
            if remaining >= 0:
                lines.append(f"   {fmt(remaining, self.currency)} left")
            else:
                lines.append(f"   {fmt(abs(remaining), self.currency)} over")
        return "\n".join(lines)

    def set_budget(self, category: str, amount: Decimal, month: str | None = None) -> str:
        month = month or today_local(self.tz).strftime("%Y-%m")
        cat = self.db.get_category(category)
        if not cat:
            names = ", ".join(c["name"] for c in self.db.get_categories("expense"))
            return f"I don't have a category called {category}. Expense categories: {names}."
        self.db.set_budget(int(cat["id"]), month, amount)
        return f"🎯 {cat['name']} budget set to {fmt(amount, self.currency)} for {month}."

    # ----------------------------------------------------------------- goals
    def goals_text(self) -> str:
        goals = self.db.get_goals()
        if not goals:
            return "No savings goals yet. Try: Create a savings goal for a laptop, target ₹20,000."
        lines = ["🏦 Savings goals", ""]
        for goal in goals:
            saved = money(goal["saved_amount"])
            target = money(goal["target_amount"])
            lines.append(
                f"• {goal['name']}: {fmt(saved, self.currency)} of {fmt(target, self.currency)} "
                f"({pct(saved, target)})"
            )
            if goal.get("target_date"):
                lines.append(f"   Target date: {goal['target_date']}")
        lines += ["", "Saved amounts are tracked separately and never counted as real money."]
        return "\n".join(lines)

    def create_goal(self, name: str, target: Decimal | None, target_date: str | None = None) -> str:
        if not target or target <= 0:
            return f"What is the target amount for {name}?"
        try:
            self.db.add_goal(name, target, target_date)
        except ValueError as exc:
            return f"⚠️ {exc}"
        return (
            f"🏦 Goal created: {name}\n"
            f"Target {fmt(target, self.currency)}\n"
            "Track progress with: Add ₹500 to my laptop goal."
        )

    def contribute_goal(self, goal_id: int, amount: Decimal) -> str:
        goal = next((g for g in self.db.get_goals(include_done=True) if int(g["id"]) == goal_id), None)
        if not goal:
            return "I couldn't find that goal."
        updated = self.db.contribute_goal(goal_id, amount)
        if not updated:
            return "I couldn't update that goal."
        saved = money(updated["saved_amount"])
        target = money(updated["target_amount"])
        suffix = "\n🎉 Goal reached." if updated["status"] == "done" else ""
        return (
            f"🏦 {updated['name']}: {fmt(saved, self.currency)} of {fmt(target, self.currency)} "
            f"({pct(saved, target)}){suffix}"
        )

    # --------------------------------------------------------------- context
    def financial_context(self) -> str:
        return context_block(self.db, self.currency, self.tz)


KIND_DEFAULT = {
    "expense": "Expense",
    "income": "Income",
    "transfer": "Transfer",
    "refund": "Refund",
    "adjustment": "Adjustment",
}
