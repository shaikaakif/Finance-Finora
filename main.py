"""Finora entry point: validation, database, Telegram polling and scheduler."""

from __future__ import annotations

import argparse
import json
import logging
import random
import re
import sqlite3
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from logging.handlers import RotatingFileHandler
from pathlib import Path

from telegram import Update
from telegram.error import Conflict, InvalidToken, TelegramError

from app.agent import FinoraAgent
from app.config import Config
from app.db import Database
from app.deepseek import DeepSeekClient
from app.lock import InstanceLock
from app.scheduler import Scheduler
from app.telegram_bot import build_application

TOKEN_RE = re.compile(r"\b\d{6,12}:[A-Za-z0-9_-]{30,40}\b")
SECRET_RE = re.compile(r"\bsk-[A-Za-z0-9_-]{10,}\b")


def _redact(text: str) -> str:
    return SECRET_RE.sub("sk-***", TOKEN_RE.sub("***", text))


class JsonFormatter(logging.Formatter):
    """One JSON object per line; messages are redacted, payloads are not logged."""

    def format(self, record: logging.LogRecord) -> str:
        payload = {
            "ts": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "level": record.levelname,
            "logger": record.name,
            "message": _redact(record.getMessage()),
        }
        if record.exc_info:
            payload["exception"] = _redact(self.formatException(record.exc_info))
        return json.dumps(payload, ensure_ascii=False)


def setup_logging(level: str, log_file: Path | None = None) -> None:
    formatter = JsonFormatter()
    handlers: list[logging.Handler] = [logging.StreamHandler(sys.stdout)]
    if log_file:
        log_file.parent.mkdir(parents=True, exist_ok=True)
        handlers.append(RotatingFileHandler(
            log_file, maxBytes=2_000_000, backupCount=3, encoding="utf-8"
        ))
    for handler in handlers:
        handler.setFormatter(formatter)
    logging.basicConfig(
        level=getattr(logging, level, logging.INFO),
        handlers=handlers,
        force=True,
    )
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("telegram").setLevel(logging.WARNING)
    logging.getLogger("matplotlib").setLevel(logging.WARNING)


def telegram_preflight(token: str, timeout: float = 15.0,
                       attempts: int = 3) -> tuple[bool, str]:
    """Verify the token without letting PTB print it in a traceback."""
    request = urllib.request.Request(f"https://api.telegram.org/bot{token}/getMe")
    for attempt in range(attempts):
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                payload = json.loads(response.read().decode("utf-8"))
            if payload.get("ok"):
                return True, payload.get("result", {}).get("username", "")
            return False, payload.get("description", "token rejected")
        except urllib.error.HTTPError as exc:
            return False, f"HTTP {exc.code}"
        except (urllib.error.URLError, TimeoutError, OSError):
            if attempt + 1 >= attempts:
                return False, "network error"
            time.sleep(1.0 + random.random())
        except ValueError:
            return False, "invalid response"
    return False, "network error"


def print_check(config: Config) -> int:
    errors, warnings = config.validate()
    print("Finora configuration check")
    token_state = "missing/placeholder" if not config.telegram_configured else (
        "set, format OK" if config.telegram_token_format_ok else "set, INVALID FORMAT"
    )
    print(f"  Telegram token : {token_state}")
    print(f"  DeepSeek key   : {'set' if config.deepseek_configured else 'MISSING/PLACEHOLDER'}")
    print(f"  DeepSeek model : {config.deepseek_model}")
    print(f"  Allowed users  : {len(config.allowed_user_ids)}")
    print(f"  Currency       : {config.currency}")
    print(f"  Timezone       : {config.timezone}")
    print(f"  Data dir       : {config.data_dir}")
    print(f"  Database       : {config.db_path}")
    print(f"  Output dir     : {config.output_dir}")
    print(f"  Daily report   : {config.daily_report_time} {config.timezone}")
    print(f"  Catch-up       : {'on' if config.daily_catchup else 'off'}")
    print(f"  Pricing        : {'configured' if config.pricing_configured else 'not configured'}")
    b = config.budgets
    print(f"  Input budget   : {b.total_input} est tokens "
          f"(core {b.core}, active {b.active}, retrieved {b.retrieved}, recent {b.recent})")
    for warning in warnings:
        print(f"  WARN: {warning}")
    for error in errors:
        print(f"  ERROR: {error}")
    if not errors:
        print("  Result: ready to start.")
    return 1 if errors else 0


def print_health(config: Config) -> int:
    errors, _ = config.validate()
    print("Finora health check")
    for error in errors:
        print(f"  CONFIG ERROR: {error}")

    database_ok = False
    if not config.db_path.exists():
        print(f"  Database : missing ({config.db_path})")
    else:
        try:
            connection = sqlite3.connect(str(config.db_path))
            try:
                version = connection.execute("PRAGMA user_version").fetchone()[0]
                accounts = connection.execute("SELECT COUNT(*) FROM accounts").fetchone()[0]
                transactions = connection.execute("SELECT COUNT(*) FROM transactions").fetchone()[0]
                last = connection.execute(
                    "SELECT period_start FROM report_runs WHERE kind='daily' "
                    "ORDER BY period_start DESC LIMIT 1"
                ).fetchone()
            finally:
                connection.close()
            database_ok = True
            print(f"  Database : OK (schema {version}, {accounts} accounts, "
                  f"{transactions} transactions)")
            print(f"  Last daily report : {last[0] if last else 'none yet'}")
        except sqlite3.Error as exc:
            print(f"  Database : FAILED ({type(exc).__name__})")

    writable = False
    try:
        config.output_dir.mkdir(parents=True, exist_ok=True)
        probe = config.output_dir / ".healthcheck"
        probe.write_text("ok", encoding="utf-8")
        probe.unlink()
        writable = True
        print(f"  Output   : writable ({config.output_dir})")
    except OSError:
        print(f"  Output   : NOT WRITABLE ({config.output_dir})")

    lock = InstanceLock(config.data_dir / "finora.lock")
    running = not lock.acquire()
    if not running:
        lock.release()
    print(f"  Process  : {'running' if running else 'not running'}")
    print(f"  Result   : {'healthy' if database_ok and writable and running and not errors else 'attention needed'}")
    return 0 if database_ok and writable and running and not errors else 1


async def _post_init(application) -> None:
    config: Config = application.bot_data["config"]
    db: Database = application.bot_data["db"]
    scheduler = Scheduler(config, db, application.bot)
    application.bot_data["scheduler"] = scheduler
    scheduler.start()


async def _post_shutdown(application) -> None:
    scheduler: Scheduler | None = application.bot_data.get("scheduler")
    if scheduler:
        await scheduler.stop()
    agent: FinoraAgent | None = application.bot_data.get("agent")
    db: Database | None = application.bot_data.get("db")
    if agent:
        await agent.client.aclose()
    if db:
        db.close()


def main() -> int:
    parser = argparse.ArgumentParser(description="Finora - private financial intelligence")
    parser.add_argument("--check", action="store_true", help="validate configuration and exit")
    parser.add_argument("--init", action="store_true", help="create/migrate the database and exit")
    parser.add_argument("--health", action="store_true", help="check database, output and running state")
    args = parser.parse_args()

    config = Config.load()
    config.data_dir.mkdir(parents=True, exist_ok=True)
    setup_logging(config.log_level, config.data_dir / "logs" / "finora.log")
    log = logging.getLogger("finora")

    if args.check:
        return print_check(config)

    if args.health:
        return print_health(config)

    if args.init:
        config.data_dir.mkdir(parents=True, exist_ok=True)
        config.output_dir.mkdir(parents=True, exist_ok=True)
        db = Database(config.db_path)
        print(f"Database ready: {config.db_path}")
        db.close()
        return 0

    errors, warnings = config.validate()
    if errors:
        for error in errors:
            log.error(error)
        print("Fix the configuration in .env (see .env.example).", file=sys.stderr)
        return 1
    for warning in warnings:
        log.warning(warning)

    lock = InstanceLock(config.data_dir / "finora.lock")
    if not lock.acquire():
        log.error("Another Finora instance is already running in %s.", config.data_dir)
        return 1

    try:
        ok, detail = telegram_preflight(config.telegram_bot_token)
        if not ok:
            if detail.startswith(("HTTP 401", "HTTP 404")):
                log.error(
                    "Telegram rejected the bot token (%s). Generate a fresh token with "
                    "@BotFather -> /token, put it in .env, and restart. Never share it.",
                    detail,
                )
                return 1
            log.warning("Telegram preflight failed (%s); letting polling retry.", detail)
        elif detail:
            log.info("Telegram bot: @%s", detail)

        config.data_dir.mkdir(parents=True, exist_ok=True)
        config.output_dir.mkdir(parents=True, exist_ok=True)
        db = Database(config.db_path)
        client = DeepSeekClient(config, db)
        agent = FinoraAgent(config, db, client)
        app = build_application(config, db, agent)
        app.post_init = _post_init
        app.post_shutdown = _post_shutdown

        log.info(
            "Finora starting: model=%s db=%s allowed_users=%d",
            config.deepseek_model, config.db_path, len(config.allowed_user_ids),
        )
        try:
            app.run_polling(
                allowed_updates=Update.ALL_TYPES,
                drop_pending_updates=False,
                bootstrap_retries=5,
            )
        except (InvalidToken, Conflict) as exc:
            log.error("Telegram startup failed: %s", type(exc).__name__)
            return 1
        except TelegramError as exc:
            log.error("Telegram polling failed: %s", type(exc).__name__)
            return 1
        except KeyboardInterrupt:
            log.info("Interrupted.")
        return 0
    finally:
        lock.release()
        log.info("Stopped.")


if __name__ == "__main__":
    raise SystemExit(main())
