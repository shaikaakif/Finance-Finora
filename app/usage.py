"""Token usage reports. Costs appear only when pricing is configured."""

from __future__ import annotations

from typing import Any

from .db import Database


def _n(value: Any) -> str:
    try:
        return f"{int(value or 0):,}"
    except (TypeError, ValueError):
        return "0"


def _cost(summary: dict[str, Any]) -> str:
    priced = int(summary.get("priced") or 0)
    unpriced = int(summary.get("unpriced") or 0)
    cost = summary.get("cost")
    if priced == 0:
        return "unavailable (pricing not configured)"
    text = f"${float(cost or 0):.4f}"
    if unpriced > 0:
        text += f" (partial: {unpriced} request(s) unpriced)"
    return text


def _summary_lines(summary: dict[str, Any], title: str) -> list[str]:
    return [
        title,
        f"Requests: {_n(summary.get('requests'))} "
        f"(ok {_n(summary.get('ok_requests'))}, errors {_n(summary.get('errors'))})",
        f"Input: {_n(summary.get('input_tokens'))} tokens · "
        f"Output: {_n(summary.get('output_tokens'))} · "
        f"Total: {_n(summary.get('total_tokens'))}",
        f"Cached: {_n(summary.get('cached_tokens'))} · "
        f"Cache misses: {_n(summary.get('cache_miss_tokens'))} · "
        f"Reasoning: {_n(summary.get('reasoning_tokens'))}",
        f"Estimated cost: {_cost(summary)}",
    ]


def usage_report(db: Database) -> str:
    total = db.usage_summary("all")
    today = db.usage_summary("today")
    lines = _summary_lines(total, "TOKEN USAGE — all time")
    lines.append(
        f"Today: {_n(today.get('requests'))} requests · "
        f"in {_n(today.get('input_tokens'))} · out {_n(today.get('output_tokens'))} · "
        f"cost {_cost(today)}"
    )
    recent = db.usage_recent(3)
    if recent:
        lines.append("Recent:")
        for row in recent:
            stamp = str(row.get("ts") or "")[:16]
            if row.get("error"):
                lines.append(f"- {stamp} {row.get('request_type')}: error")
            else:
                lines.append(
                    f"- {stamp} {row.get('request_type')}: "
                    f"in {_n(row.get('input_tokens'))} / out {_n(row.get('output_tokens'))} "
                    f"/ cached {_n(row.get('cached_tokens'))}"
                )
    lines.append("Actual counts come from DeepSeek when reported; estimates are local.")
    return "\n".join(lines)


def weekly_report(db: Database) -> str:
    lines = _summary_lines(db.usage_summary("week"), "TOKEN USAGE — last 7 days")
    lines.append("Period uses UTC timestamps.")
    return "\n".join(lines)


def monthly_report(db: Database) -> str:
    lines = _summary_lines(db.usage_summary("month"), "TOKEN USAGE — this calendar month")
    lines.append("Period uses UTC timestamps.")
    return "\n".join(lines)
