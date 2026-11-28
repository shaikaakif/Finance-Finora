"""Shared test fixtures. Every test uses an isolated temporary database."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import pytest

from app.agent import FinoraAgent
from app.config import Budgets, Config
from app.db import Database
from app.service import FinanceService


def make_config(tmp_path: Path, **overrides) -> Config:
    config = Config(
        telegram_bot_token="123456789:" + "A" * 35,
        deepseek_api_key="",
        deepseek_base_url="https://api.deepseek.com",
        deepseek_model="deepseek-flash",
        allowed_user_ids=frozenset({4242}),
        currency="INR",
        timezone="Asia/Kolkata",
        db_path=tmp_path / "finora.db",
        data_dir=tmp_path,
        output_dir=tmp_path / "output",
        log_level="WARNING",
        request_timeout=5.0,
        max_retries=0,
        budgets=Budgets(),
        compact_threshold=0.75,
        recent_window=10,
        compact_min_eligible=6,
        compact_cooldown=1800,
        compact_transcript_tokens=6000,
        price_cache_hit=None,
        price_cache_miss=None,
        price_output=None,
        daily_report_time="23:59",
        daily_catchup=True,
        monthly_reminder=False,
        monthly_reminder_time="21:00",
        enable_reactions=False,
        enable_ai_parse=False,
        default_account="Cash",
        fx_refresh=False,
    )
    return replace(config, **overrides)


class DummyClient:
    """No network in deterministic tests."""

    async def chat(self, *args, **kwargs):
        raise AssertionError("The AI client must not be called in this test.")


@pytest.fixture
def config(tmp_path: Path) -> Config:
    (tmp_path / "output").mkdir(parents=True, exist_ok=True)
    return make_config(tmp_path)


@pytest.fixture
def db(config: Config):
    database = Database(config.db_path)
    yield database
    database.close()


@pytest.fixture
def service(config: Config, db: Database) -> FinanceService:
    return FinanceService(db, config.currency, config.timezone, config.default_account)


@pytest.fixture
def agent(config: Config, db: Database) -> FinoraAgent:
    return FinoraAgent(config, db, DummyClient())

# End of fixtures
