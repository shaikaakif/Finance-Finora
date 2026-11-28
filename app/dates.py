"""Natural date and report-period interpretation in the user's timezone."""

from __future__ import annotations

import calendar
import re
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

MONTHS = {
    name.lower(): index
    for index, name in enumerate(calendar.month_name) if name
}
MONTHS.update({
    name.lower(): index
    for index, name in enumerate(calendar.month_abbr) if name
})
WEEKDAYS = {
    name.lower(): index
    for index, name in enumerate(calendar.day_name)
}
WEEKDAYS.update({
    name.lower(): index
    for index, name in enumerate(calendar.day_abbr)
})


@dataclass(frozen=True)
class Period:
    start: date
    end: date
    label: str

    @property
    def days(self) -> int:
        return (self.end - self.start).days + 1


def tzinfo(name: str) -> ZoneInfo:
    try:
        return ZoneInfo(name)
    except Exception:
        return ZoneInfo("UTC")


def now_local(tz_name: str) -> datetime:
    return datetime.now(tzinfo(tz_name))


def today_local(tz_name: str) -> date:
    return now_local(tz_name).date()


def parse_date(text: str, tz_name: str, base: date | None = None) -> date | None:
    """Parse explicit transaction dates. Returns None when no date is stated."""
    raw = (text or "").strip().lower()
    now = base or today_local(tz_name)
    if not raw:
        return None

    if re.search(r"\btoday\b", raw):
        return now
    if re.search(r"\byesterday\b", raw):
        return now - timedelta(days=1)
    if re.search(r"\bday before yesterday\b", raw):
        return now - timedelta(days=2)

    # ISO date.
    match = re.search(r"\b(20\d{2})-(\d{1,2})-(\d{1,2})\b", raw)
    if match:
        try:
            return date(int(match.group(1)), int(match.group(2)), int(match.group(3)))
        except ValueError:
            return None

    # DD/MM/YYYY or DD-MM-YYYY (Indian convention).
    match = re.search(r"\b(\d{1,2})[/-](\d{1,2})[/-](20\d{2})\b", raw)
    if match:
        try:
            return date(int(match.group(3)), int(match.group(2)), int(match.group(1)))
        except ValueError:
            return None

    # "last friday", "this monday", "on friday".
    match = re.search(r"\b(?:last|this|on|previous)?\s*(monday|tuesday|wednesday|thursday|friday|saturday|sunday)\b", raw)
    if match:
        target = WEEKDAYS[match.group(1)]
        delta = (now.weekday() - target) % 7
        if re.search(r"\blast\b", raw):
            delta = delta or 7
        return now - timedelta(days=delta)

    # "12 Nov", "12th November 2025", "Nov 12".
    day = month = year = None
    match = re.search(r"\b(\d{1,2})(?:st|nd|rd|th)?\s+([a-z]{3,9})(?:\s+(20\d{2}))?\b", raw)
    if match and match.group(2) in MONTHS:
        day, month = int(match.group(1)), MONTHS[match.group(2)]
        year = int(match.group(3)) if match.group(3) else now.year
    else:
        match = re.search(r"\b([a-z]{3,9})\s+(\d{1,2})(?:st|nd|rd|th)?(?:\s+(20\d{2}))?\b", raw)
        if match and match.group(1) in MONTHS:
            month, day = MONTHS[match.group(1)], int(match.group(2))
            year = int(match.group(3)) if match.group(3) else now.year
    if day and month:
        try:
            parsed = date(year, month, day)
        except ValueError:
            return None
        if not re.search(r"20\d{2}", raw) and parsed > now:
            parsed = date(year - 1, month, day)
        return parsed

    # "on the 12th" within the current month.
    match = re.search(r"\b(\d{1,2})(?:st|nd|rd|th)\b", raw)
    if match:
        day_num = int(match.group(1))
        try:
            parsed = now.replace(day=day_num)
        except ValueError:
            return None
        if parsed > now:
            previous = (now.replace(day=1) - timedelta(days=1))
            if day_num <= previous.day:
                parsed = previous.replace(day=day_num)
        return parsed
    return None


def parse_time(text: str) -> tuple[int, int] | None:
    match = re.search(r"\b(?:at|@)\s*(\d{1,2})(?::(\d{2}))?\s*(am|pm)?\b", text or "", re.IGNORECASE)
    if not match:
        return None
    hour = int(match.group(1))
    minute = int(match.group(2) or 0)
    suffix = (match.group(3) or "").lower()
    if suffix == "pm" and hour < 12:
        hour += 12
    if suffix == "am" and hour == 12:
        hour = 0
    if not 0 <= hour <= 23 or not 0 <= minute <= 59:
        return None
    return hour, minute


def _month_period(year: int, month: int, label: str | None = None) -> Period:
    last = calendar.monthrange(year, month)[1]
    return Period(date(year, month, 1), date(year, month, last),
                  label or f"{calendar.month_name[month]} {year}")


def month_period(year: int, month: int) -> Period:
    return _month_period(year, month)


def resolve_period(text: str, tz_name: str, default: str = "month") -> Period:
    """Resolve report ranges: this/last week, rolling 7 days, month names, year."""
    raw = (text or "").lower()
    now = today_local(tz_name)
    if re.search(r"\blast\s+7\s+days\b|\brolling\s+7\b|\bseven\s+days\b|\bpast\s+week\b", raw):
        return Period(now - timedelta(days=6), now, "Last 7 days")
    if re.search(r"\b(last|previous)\s+week\b", raw):
        start = now - timedelta(days=now.weekday() + 7)
        return Period(start, start + timedelta(days=6), "Last week")
    if re.search(r"\b(this|current)\s+week\b|\bweekly\b", raw):
        start = now - timedelta(days=now.weekday())
        return Period(start, now, "This week")
    if re.search(r"\b(last|previous)\s+month\b", raw):
        first = now.replace(day=1) - timedelta(days=1)
        return _month_period(first.year, first.month, "Last month")
    if re.search(r"\bthis\s+month\b|\bmonthly\b|\bthis\s+month's\b", raw):
        return Period(now.replace(day=1), now, f"{calendar.month_name[now.month]} {now.year}")
    if re.search(r"\byear\b", raw):
        return Period(date(now.year, 1, 1), now, f"{now.year} so far")

    # A named month, optionally with a year: "November", "Oct 2025".
    for name, month in MONTHS.items():
        match = re.search(rf"\b{re.escape(name)}\b(?:\s+(20\d{{2}}))?", raw)
        if not match:
            continue
        year = int(match.group(1)) if match.group(1) else now.year
        if not match.group(1) and month > now.month:
            year -= 1
        return _month_period(year, month)

    if default == "day":
        return Period(now, now, "Today")
    if default == "week":
        return Period(now - timedelta(days=now.weekday()), now, "This week")
    return Period(now.replace(day=1), now, f"{calendar.month_name[now.month]} {now.year}")


def previous_period(period: Period) -> Period:
    if period.days >= 28:
        first = period.start
        prev_last = first - timedelta(days=1)
        return _month_period(prev_last.year, prev_last.month)
    return Period(
        period.start - timedelta(days=period.days),
        period.start - timedelta(days=1),
        "Previous period",
    )


def range_clause(period: Period) -> tuple[str, str]:
    return period.start.isoformat(), period.end.isoformat()
