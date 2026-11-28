"""Scheduler timing, catch-up and duplicate-safe delivery."""

from __future__ import annotations

import asyncio
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from app.db import Database
from app.scheduler import Scheduler, due_daily_date
from tests.conftest import make_config


class FakeBot:
    def __init__(self, fail: bool = False):
        self.fail = fail
        self.messages: list[str] = []

    async def send_message(self, chat_id, text):
        if self.fail:
            raise RuntimeError("network down")
        self.messages.append(text)


def _now(hour=23, minute=59):
    return datetime(2026, 11, 28, hour, minute, tzinfo=ZoneInfo("Asia/Kolkata"))


def test_due_date_respects_time_and_catchup():
    assert due_daily_date(_now(23, 59), "23:59", True) == date(2026, 11, 28)
    assert due_daily_date(_now(10, 0), "23:59", False) is None
    assert due_daily_date(_now(10, 0), "23:59", True) == date(2026, 11, 27)


def test_daily_report_is_sent_once(tmp_path):
    config = make_config(tmp_path, daily_report_time="00:00", daily_catchup=False,
                         monthly_reminder=False)
    (tmp_path / "output").mkdir(exist_ok=True)
    db = Database(config.db_path)
    bot = FakeBot()
    scheduler = Scheduler(config, db, bot)
    try:
        asyncio.run(scheduler.tick(_now(12, 0)))
        asyncio.run(scheduler.tick(_now(12, 0)))
        assert len(bot.messages) == 1
        assert db.report_already_sent("daily", "2026-11-28", "2026-11-28")
    finally:
        db.close()


def test_failed_delivery_releases_claim_for_retry(tmp_path):
    config = make_config(tmp_path, daily_report_time="00:00", daily_catchup=False,
                         monthly_reminder=False)
    (tmp_path / "output").mkdir(exist_ok=True)
    db = Database(config.db_path)
    failing = FakeBot(fail=True)
    scheduler = Scheduler(config, db, failing)
    try:
        asyncio.run(scheduler.tick(_now(12, 0)))
        assert not db.report_already_sent("daily", "2026-11-28", "2026-11-28")
        working = FakeBot()
        scheduler.bot = working
        asyncio.run(scheduler.tick(_now(12, 1)))
        assert len(working.messages) == 1
    finally:
        db.close()


def test_catchup_sends_yesterday_once(tmp_path):
    config = make_config(tmp_path, daily_report_time="23:59", daily_catchup=True,
                         monthly_reminder=False)
    (tmp_path / "output").mkdir(exist_ok=True)
    db = Database(config.db_path)
    bot = FakeBot()
    scheduler = Scheduler(config, db, bot)
    try:
        asyncio.run(scheduler.tick(_now(9, 0)))
        asyncio.run(scheduler.tick(_now(9, 1)))
        assert len(bot.messages) == 1
        assert db.report_already_sent("daily", "2026-11-27", "2026-11-27")
    finally:
        db.close()
