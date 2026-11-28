"""Deterministic reporting engine. The database, never the AI, computes totals."""

from __future__ import annotations

from calendar import monthrange
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from typing import Any

from .dates import Period, previous_period, today_local
from .db import Database
from .money import fmt, money, pct

WEEKDAYS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]


@dataclass
class ReportData:
    period: Period
    income: Decimal = Decimal("0.00")
    expenses: Decimal = Decimal("0.00")
    refunds: Decimal = Decimal("0.00")
    transfers: Decimal = Decimal("0.00")
    adjustments: Decimal = Decimal("0.00")
    by_category: dict[str, Decimal] = field(default_factory=dict)
    income_by_category: dict[str, Decimal] = field(default_factory=dict)
    by_account: dict[str, Decimal] = field(default_factory=dict)
    daily_expense: dict[str, Decimal] = field(default_factory=dict)
    daily_income: dict[str, Decimal] = field(default_factory=dict)
    largest: list[dict[str, Any]] = field(default_factory=list)
    count: int = 0
    expense_count: int = 0
    income_count: int = 0

    @property
    def net_expense(self) -> Decimal:
        return money(self.expenses - self.refunds)

    @property
    def net(self) -> Decimal:
        return money(self.income - self.net_expense)

    @property
    def savings_rate(self) -> Decimal:
        if self.income <= 0:
            return Decimal("0")
        return (self.net / self.income * 100).quantize(Decimal("1"))


def build(db: Database, period: Period) -> ReportData:
    rows = db.range_transactions(period.start, period.end)
    data = ReportData(period=period)
    categories = {int(c["id"]): c for c in db.get_categories()}
    accounts = {int(a["id"]): a for a in db.get_accounts(active_only=False)}
    expenses: dict[str, Decimal] = defaultdict(lambda: Decimal("0.00"))
    income_cats: dict[str, Decimal] = defaultdict(lambda: Decimal("0.00"))
    by_account: dict[str, Decimal] = defaultdict(lambda: Decimal("0.00"))
    daily_expense: dict[str, Decimal] = defaultdict(lambda: Decimal("0.00"))
    daily_income: dict[str, Decimal] = defaultdict(lambda: Decimal("0.00"))

    for row in rows:
        amount = money(row["amount"])
        kind = row["type"]
        day = str(row["occurred_at"])[:10]
        category = (categories.get(row["category_id"]) or {}).get("name") or "Uncategorised"
        account = (accounts.get(row["account_id"]) or {}).get("name") or "Unknown"
        if kind == "income":
            data.income += amount
            data.income_count += 1
            income_cats[category] += amount
            by_account[account] += amount
            daily_income[day] += amount
        elif kind == "expense":
            data.expenses += amount
            data.expense_count += 1
            expenses[category] += amount
            by_account[account] -= amount
            daily_expense[day] += amount
            data.largest.append(row)
        elif kind == "refund":
            data.refunds += amount
            expenses[category] -= amount
            by_account[account] += amount
            daily_expense[day] -= amount
        elif kind == "transfer":
            data.transfers += amount
            source = (accounts.get(row["account_id"]) or {}).get("name") or "Unknown"
            target = (accounts.get(row["to_account_id"]) or {}).get("name") or "Unknown"
            by_account[source] -= amount
            by_account[target] += amount
        elif kind == "adjustment":
            data.adjustments += amount

    data.by_category = {k: money(v) for k, v in expenses.items() if v != 0}
    data.income_by_category = {k: money(v) for k, v in income_cats.items()}
    data.by_account = {k: money(v) for k, v in by_account.items() if v != 0}
    data.daily_expense = {k: money(v) for k, v in daily_expense.items()}
    data.daily_income = {k: money(v) for k, v in daily_income.items()}
    data.count = len(rows)
    data.largest.sort(key=lambda r: money(r["amount"]), reverse=True)
    data.largest = data.largest[:5]
    return data


def _signed(value: Decimal, currency: str) -> str:
    sign = "+" if value > 0 else ""
    return f"{sign}{fmt(value, currency)}"


def _date_label(day: date) -> str:
    return f"{WEEKDAYS[day.weekday()]} {day.day} {day.strftime('%b %Y')}"


def daily_text(db: Database, currency: str = "INR", day: date | str | None = None,
               tz_name: str = "Asia/Kolkata") -> str:
    if isinstance(day, str):
        day = date.fromisoformat(day)
    day = day or today_local(tz_name)
    data = build(db, Period(day, day, "Today"))
    if data.count == 0:
        return f"📊 Daily summary · {day.day} {day.strftime('%b')}\n\nNo transactions recorded on this date."
    lines = [
        f"📊 Daily summary · {_date_label(day)}",
        "",
        f"💰 Income: {fmt(data.income, currency)}",
        f"💸 Expenses: {fmt(data.net_expense, currency)}",
        f"📈 Net movement: {_signed(data.net, currency)}",
    ]
    if data.by_category:
        lines.append("")
        lines.append("Expenses by category")
        for name, amount in sorted(data.by_category.items(), key=lambda x: x[1], reverse=True)[:6]:
            if amount > 0:
                lines.append(f"• {name}: {fmt(amount, currency)}")
    if data.transfers:
        lines.append(f"\n🔁 Transfers: {fmt(data.transfers, currency)} (not counted as spending)")
    lines.append(f"\n🧾 {data.count} transaction{'s' if data.count != 1 else ''}")
    return "\n".join(lines)


def period_text(db: Database, period: Period, currency: str = "INR",
                title: str | None = None, include_comparison: bool = True,
                include_observations: bool = True) -> str:
    data = build(db, period)
    heading = title or _title_for(period)
    lines = [f"📊 {heading}", f"📅 {_range_label(period)}", ""]
    if data.count == 0:
        lines.append("No transactions recorded in this period.")
        return "\n".join(lines)
    lines += [
        f"💰 Income: {fmt(data.income, currency)}",
        f"💸 Expenses: {fmt(data.net_expense, currency)}",
        f"📈 Net movement: {_signed(data.net, currency)}",
        f"🧾 {data.count} transactions",
    ]
    if data.refunds:
        lines.insert(3, f"↩️ Refunds: {fmt(data.refunds, currency)}")

    if data.by_category:
        lines += ["", "Spending by category"]
        total = sum((v for v in data.by_category.values() if v > 0), Decimal("0"))
        for name, amount in sorted(data.by_category.items(), key=lambda x: x[1], reverse=True)[:8]:
            if amount <= 0:
                continue
            lines.append(f"• {name}: {fmt(amount, currency)} · {pct(amount, total)}")

    if data.income_by_category:
        lines += ["", "Income"]
        for name, amount in sorted(data.income_by_category.items(), key=lambda x: x[1], reverse=True)[:5]:
            lines.append(f"• {name}: {fmt(amount, currency)}")

    if period.days >= 7 and data.daily_expense:
        lines += ["", "Daily spending"]
        for day_str, amount in sorted(data.daily_expense.items()):
            if amount > 0:
                label = date.fromisoformat(day_str).strftime("%d %b")
                lines.append(f"• {label}: {fmt(amount, currency)}")
        if len(data.daily_expense) > 14:
            lines = _compress_daily(lines, currency)

    if include_comparison:
        previous = previous_period(period)
        prev_data = build(db, previous)
        if prev_data.count and data.count:
            change = data.net_expense - prev_data.net_expense
            direction = "more" if change > 0 else "less"
            lines += [
                "",
                f"Compared with {_range_label(previous)}: "
                f"{fmt(abs(change), currency)} {direction} spending",
            ]
            if prev_data.income > 0:
                lines.append(
                    f"Savings rate: {data.savings_rate}% (previous {prev_data.savings_rate}%)"
                )

    if data.largest:
        lines += ["", "Largest expenses"]
        for row in data.largest[:3]:
            category = row.get("category") or "Uncategorised"
            lines.append(
                f"• {fmt(row['amount'], currency)} · {row['description']} ({category})"
            )

    if include_observations:
        notes = observations(data, currency)
        if notes:
            lines += ["", "Observations"] + [f"• {note}" for note in notes]

    lines += ["", "Account balances"]
    for account in db.balances():
        lines.append(f"• {account['name']}: {fmt(account['balance'], currency)}")

    if period.days >= 25:
        budget_lines = _budget_lines(db, period.end.strftime("%Y-%m"), currency)
        if budget_lines:
            lines += ["", "Budgets"] + budget_lines

    return "\n".join(lines)


def _grid(headers: list[str], rows: list[list[str]], right: tuple[int, ...] = ()) -> str:
    widths = [len(head) for head in headers]
    for row in rows:
        for index, cell in enumerate(row):
            widths[index] = max(widths[index], len(str(cell)))
    def line(values: list[str]) -> str:
        cells = []
        for index, value in enumerate(values):
            text = str(value)
            cells.append(text.rjust(widths[index]) if index in right else text.ljust(widths[index]))
        return "  ".join(cells).rstrip()
    return "\n".join([line(headers)] + [line(row) for row in rows])


def table_text(db: Database, period: Period, currency: str = "INR",
               title: str | None = None) -> str:
    """Compact monospace tables for the Telegram text view."""
    from html import escape

    data = build(db, period)
    heading = title or _title_for(period)
    lines = [f"📊 {heading}", f"📅 {_range_label(period)}"]
    if data.count == 0:
        lines.append("")
        lines.append("No transactions recorded in this period.")
        return "\n".join(lines)

    summary = [["Income", fmt(data.income, currency)],
               ["Spending", fmt(data.net_expense, currency)]]
    if data.refunds:
        summary.insert(1, ["Refunds", fmt(data.refunds, currency)])
    summary += [["Net", _signed(data.net, currency)],
                ["Savings rate", f"{data.savings_rate}%"],
                ["Transactions", str(data.count)]]
    blocks = [("Summary", _grid(["Item", "Amount"], summary, right=(1,)))]

    positive = sorted(((k, v) for k, v in data.by_category.items() if v > 0),
                      key=lambda x: x[1], reverse=True)[:10]
    total = sum((v for _, v in positive), Decimal("0"))
    if positive:
        rows = [[name, fmt(value, currency), pct(value, total)] for name, value in positive]
        blocks.append(("Spending by category", _grid(["Category", "Amount", "Share"], rows, right=(1, 2))))

    if data.income_by_category:
        rows = [[name, fmt(value, currency)] for name, value in
                sorted(data.income_by_category.items(), key=lambda x: x[1], reverse=True)[:8]]
        blocks.append(("Income", _grid(["Source", "Amount"], rows, right=(1,))))

    accounts = db.balances()
    if accounts:
        rows = [[a["name"][:18], fmt(a["balance"], currency)] for a in accounts[:10]]
        blocks.append(("Account balances", _grid(["Account", "Balance"], rows, right=(1,))))

    for name, table in blocks:
        lines += ["", name, f"<pre>{escape(table)}</pre>"]
    return "\n".join(lines)


def _compress_daily(lines: list[str], currency: str = "INR") -> list[str]:
    start = lines.index("Daily spending")
    head, tail = lines[:start], lines[start + 1:]
    daily = [line for line in tail if line.startswith("• ")]
    rest = [line for line in tail if not line.startswith("• ")]
    total = Decimal("0")
    for line in daily:
        try:
            total += money(line.split(": ")[-1].replace("₹", "").replace(",", ""))
        except Exception:
            pass
    summary = f"• {len(daily)} active days · total {fmt(total, currency)} across the period"
    return head + ["Daily spending", summary] + rest


def _budget_lines(db: Database, month: str, currency: str) -> list[str]:
    rows = db.get_budgets(month)
    if not rows:
        return []
    start = date.fromisoformat(f"{month}-01")
    month_end = start.replace(day=monthrange(start.year, start.month)[1])
    spent_by_category = build(db, Period(start, month_end, month)).by_category
    out = []
    for budget in rows:
        spent = money(spent_by_category.get(budget["category"], 0))
        limit = money(budget["amount"])
        out.append(
            f"• {budget['category']}: {fmt(spent, currency)} of {fmt(limit, currency)} "
            f"({pct(spent, limit)})"
        )
    return out


def observations(data: ReportData, currency: str = "INR") -> list[str]:
    notes: list[str] = []
    positive = [(k, v) for k, v in data.by_category.items() if v > 0]
    if positive:
        name, amount = max(positive, key=lambda x: x[1])
        share = pct(amount, sum((v for _, v in positive), Decimal("0")))
        notes.append(f"{name} is the largest category at {fmt(amount, currency)} ({share}).")
    active_days = [v for v in data.daily_expense.values() if v > 0]
    if data.period.days >= 7 and active_days:
        idle = data.period.days - len(active_days)
        if idle > 0:
            notes.append(f"{idle} day{'s' if idle != 1 else ''} had no recorded spending.")
        highest = max(active_days)
        notes.append(f"Highest single day: {fmt(highest, currency)}.")
    if data.income > 0 and data.net > 0:
        notes.append(f"You kept {data.savings_rate}% of recorded income.")
    elif data.income > 0 and data.net < 0:
        notes.append("Spending exceeded recorded income in this period.")
    return notes[:3]


def _title_for(period: Period) -> str:
    if period.days == 1:
        return "Daily report"
    if period.days == 7:
        return "Weekly report"
    if period.start.day == 1:
        return f"Monthly report · {period.start.strftime('%B %Y')}"
    return "Financial report"


def _range_label(period: Period) -> str:
    if period.start.year == period.end.year:
        left = period.start.strftime("%d %b")
    else:
        left = period.start.strftime("%d %b %Y")
    return f"{left} – {period.end.strftime('%d %b %Y')}"


def context_block(db: Database, currency: str = "INR", tz_name: str = "Asia/Kolkata",
                  month: str | None = None) -> str:
    """Compact financial context for the AI. Structured, not a data dump."""
    today = today_local(tz_name)
    month = month or today.strftime("%Y-%m")
    month_start = today.replace(day=1)
    month_data = build(db, Period(month_start, today, "This month"))
    week_data = build(db, Period(today.fromordinal(today.toordinal() - 6), today, "Last 7 days"))
    lines = [f"FINANCIAL SNAPSHOT ({currency}, local date {today.isoformat()})"]
    lines.append("Accounts: " + " | ".join(
        f"{a['name']} {fmt(a['balance'], currency)}" for a in db.balances()
    ))
    lines.append(
        f"This month: income {fmt(month_data.income, currency)}, "
        f"spending {fmt(month_data.net_expense, currency)}, net {_signed(month_data.net, currency)}"
    )
    if month_data.by_category:
        top = sorted(month_data.by_category.items(), key=lambda x: x[1], reverse=True)[:4]
        lines.append("Top categories: " + ", ".join(f"{k} {fmt(v, currency)}" for k, v in top if v > 0))
    lines.append(
        f"Last 7 days: income {fmt(week_data.income, currency)}, "
        f"spending {fmt(week_data.net_expense, currency)}"
    )
    budgets = db.get_budgets(month)
    if budgets:
        lines.append("Budgets: " + " | ".join(
            f"{b['category']} {fmt(b['amount'], currency)}" for b in budgets[:5]
        ))
    goals = db.get_goals()
    if goals:
        lines.append("Savings goals: " + " | ".join(
            f"{g['name']} {fmt(g['saved_amount'], currency)}/{fmt(g['target_amount'], currency)}"
            for g in goals[:4]
        ))
    recent = db.list_transactions(limit=6)
    if recent:
        lines.append("Recent transactions:")
        for row in recent:
            sign = "+" if row["type"] == "income" else "-" if row["type"] == "expense" else "→"
            lines.append(
                f"- {str(row['occurred_at'])[:10]} {sign}{fmt(row['amount'], currency)} "
                f"{row['description']} [{row['type']}, {row.get('account') or ''}]"
            )
    return "\n".join(lines)
