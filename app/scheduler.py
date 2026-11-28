"""Reliable local scheduler for Finora reports. No external worker needed."""

from __future__ import annotations

import asyncio
import contextlib
import logging
from datetime import date, datetime, time as dtime, timedelta

from telegram import Bot
from telegram.error import TelegramError

from .config import Config
from .db import Database
from . import files, fx
from .reports import daily_text
from .dates import Period, now_local, tzinfo
from .telegram_bot import split_message

log = logging.getLogger(__name__)

TICK_SECONDS = 30


def due_daily_date(now: datetime, report_time: str, catchup: bool) -> date | None:
    """Latest daily report that should exist at this local time."""
    hour, minute = (int(part) for part in report_time.split(":"))
    target = dtime(hour=hour, minute=minute)
    if now.time() >= target:
        due = now.date()
    elif catchup:
        due = now.date() - timedelta(days=1)
    else:
        return None
    return due


class Scheduler:
    def __init__(self, config: Config, db: Database, bot: Bot):
        self.config = config
        self.db = db
        self.bot = bot
        self._task: asyncio.Task | None = None
        self._chat_id = sorted(config.allowed_user_ids)[0] if config.allowed_user_ids else None
        self._stopping = False
        self._fx_day: date | None = None

    def start(self) -> None:
        if self._task is None or self._task.done():
            self._stopping = False
            self._task = asyncio.create_task(self._loop(), name="finora-scheduler")
            log.info("Scheduler started: daily report at %s %s",
                     self.config.daily_report_time, self.config.timezone)

    async def stop(self) -> None:
        self._stopping = True
        if self._task is None:
            return
        self._task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await self._task
        self._task = None
        log.info("Scheduler stopped.")

    async def _loop(self) -> None:
        while not self._stopping:
            try:
                await self.tick()
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("Scheduler tick failed; will retry.")
            await asyncio.sleep(TICK_SECONDS)

    async def tick(self, now: datetime | None = None) -> None:
        if self._chat_id is None:
            return
        now = now or now_local(self.config.timezone)
        if self.config.fx_refresh and self._fx_day != now.date():
            self._fx_day = now.date()
            await asyncio.to_thread(fx.refresh, self.config.data_dir)
        await self._daily(now)
        if self.config.monthly_reminder:
            await self._monthly_reminder(now)

    async def _daily(self, now: datetime) -> None:
        due = due_daily_date(now, self.config.daily_report_time, self.config.daily_catchup)
        if due is None:
            return
        day = due.isoformat()
        if self.db.report_already_sent("daily", day, day):
            return
        if not self.db.record_report_run("daily", day, day, self._chat_id,
                                         {"timezone": self.config.timezone}):
            return
        text = daily_text(self.db, self.config.currency, day, self.config.timezone)
        try:
            await self._send(text)
            await self._send_pdf(due)
            log.info("Daily report delivered for %s", day)
        except Exception:
            self.db.delete_report_run("daily", day, day)
            log.exception("Daily report delivery failed; claim released for retry.")

    async def _send_pdf(self, day: date) -> None:
        try:
            result = await asyncio.to_thread(
                files.generate, self.db, self.config, "pdf", "report",
                Period(day, day, "Today"),
            )
            with result.path.open("rb") as handle:
                await self.bot.send_document(
                    chat_id=self._chat_id, document=handle,
                    filename=result.path.name, caption="📄 Today's report as PDF",
                    write_timeout=120,
                )
        except Exception:
            log.exception("Daily PDF failed; the text report was already sent.")

    async def _monthly_reminder(self, now: datetime) -> None:
        last_day = (now.replace(day=28) + timedelta(days=4)).replace(day=1) - timedelta(days=1)
        if now.date() != last_day:
            return
        hour, minute = (int(part) for part in self.config.monthly_reminder_time.split(":"))
        if now.time() < dtime(hour=hour, minute=minute):
            return
        day = now.date().isoformat()
        if not self.db.record_report_run("monthly_reminder", day, day, self._chat_id, {}):
            return
        text = ("📅 Month-end check-in\n\n"
                "Your monthly report is ready to review. Use /month for the summary "
                "or /export pdf report to download it.")
        try:
            await self._send(text)
        except Exception:
            self.db.delete_report_run("monthly_reminder", day, day)
            log.exception("Monthly reminder delivery failed; claim released.")

    async def _send(self, text: str) -> None:
        if self._chat_id is None:
            return
        for chunk in split_message(text):
            await self.bot.send_message(chat_id=self._chat_id, text=chunk)
