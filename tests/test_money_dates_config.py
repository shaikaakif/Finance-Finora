"""Money, dates and configuration tests."""

from __future__ import annotations

from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from app.config import Config, estimate_cost
from app.dates import month_period, parse_date, parse_time, resolve_period, today_local
from app.money import fmt, money, parse_amount, pct


def test_amount_formats_and_units():
    assert parse_amount("₹1,25,000") == money("125000")
    assert parse_amount("2.5k") == money("2500")
    assert parse_amount("1.5 lakh") == money("150000")
    assert parse_amount("not an amount") is None
    assert fmt("125000") == "₹1,25,000"
    assert fmt("-1000") == "-₹1,000"
    assert pct(money(25), money(200)) == "13%"


def test_relative_dates():
    base = date(2026, 11, 28)
    assert parse_date("yesterday", "Asia/Kolkata", base) == date(2026, 11, 27)
    assert parse_date("today", "Asia/Kolkata", base) == base
    assert parse_date("2026-10-01", "Asia/Kolkata", base) == date(2026, 10, 1)
    assert parse_date("1 October 2026", "Asia/Kolkata", base) == date(2026, 10, 1)
    assert parse_time("at 8:30 pm") == (20, 30)


def test_periods_are_explicit():
    today = today_local("Asia/Kolkata")
    rolling = resolve_period("last 7 days", "Asia/Kolkata", default="week")
    assert rolling.start == today - timedelta(days=6)
    assert rolling.end == today
    month = month_period(2026, 2)
    assert month.start == date(2026, 2, 1)
    assert month.end == date(2026, 2, 28)


def test_config_validation_catches_missing_secrets(tmp_path):
    from tests.conftest import make_config
    cfg = make_config(tmp_path)
    errors, warnings = cfg.validate()
    assert any("DEEPSEEK_API_KEY" in warning for warning in warnings)
    bad = make_config(tmp_path, telegram_bot_token="not-a-token", allowed_user_ids=frozenset())
    errors, warnings = bad.validate()
    assert any("TELEGRAM_BOT_TOKEN" in error for error in errors)
    assert any("TELEGRAM_ALLOWED_USER_IDS" in warning for warning in warnings)


def test_cost_is_only_estimated_when_prices_exist(tmp_path):
    from tests.conftest import make_config
    cfg = make_config(tmp_path)
    assert estimate_cost(cfg, 1000, 200, 0, 1000) is None
    priced = make_config(tmp_path, price_cache_hit=0.1, price_cache_miss=1.0, price_output=2.0)
    assert estimate_cost(priced, 1000, 100, 200, 800) == 0.00102
