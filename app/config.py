"""Finora configuration. Secrets come only from the environment/.env."""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
PLACEHOLDER_MARKERS = ("PASTE_", "YOUR_", "CHANGEME", "XXX")
TELEGRAM_TOKEN_RE = re.compile(r"^\d{6,12}:[A-Za-z0-9_-]{35}$")


def load_dotenv(path: Path) -> None:
    """Load KEY=VALUE lines without overriding real environment variables."""
    if not path.exists():
        return
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[7:].strip()
        if "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        if key:
            os.environ.setdefault(key, value)


def _env(name: str, default: str = "") -> str:
    return os.environ.get(name, default).strip()


def _int(name: str, default: int) -> int:
    try:
        return int(_env(name, str(default)))
    except ValueError:
        return default


def _float(name: str, default: float) -> float:
    try:
        return float(_env(name, str(default)))
    except ValueError:
        return default


def _optional_float(name: str) -> float | None:
    raw = _env(name)
    if not raw:
        return None
    try:
        return float(raw)
    except ValueError:
        return None


def _bool(name: str, default: bool) -> bool:
    raw = _env(name, "1" if default else "0").lower()
    return raw in {"1", "true", "yes", "on"}


def _is_placeholder(value: str) -> bool:
    upper = value.upper()
    return not value or any(marker in upper for marker in PLACEHOLDER_MARKERS)


@dataclass(frozen=True)
class Budgets:
    """Estimated-token budgets. Small by design: finance context is compact."""
    system: int = 1100
    core: int = 400
    active: int = 300
    retrieved: int = 500
    recent: int = 1400
    user: int = 1800
    output: int = 900
    total_input: int = 6000


@dataclass(frozen=True)
class Config:
    telegram_bot_token: str
    deepseek_api_key: str
    deepseek_base_url: str
    deepseek_model: str
    allowed_user_ids: frozenset[int]
    currency: str
    timezone: str
    db_path: Path
    data_dir: Path
    output_dir: Path
    log_level: str
    request_timeout: float
    max_retries: int
    budgets: Budgets
    compact_threshold: float
    recent_window: int
    compact_min_eligible: int
    compact_cooldown: int
    compact_transcript_tokens: int
    price_cache_hit: float | None
    price_cache_miss: float | None
    price_output: float | None
    daily_report_time: str
    daily_catchup: bool
    monthly_reminder: bool
    monthly_reminder_time: str
    enable_reactions: bool
    enable_ai_parse: bool
    default_account: str
    deepseek_reasoning_effort: str | None = None
    fx_refresh: bool = True

    @property
    def pricing_configured(self) -> bool:
        return (
            self.price_cache_hit is not None
            and self.price_cache_miss is not None
            and self.price_output is not None
        )

    @property
    def deepseek_configured(self) -> bool:
        return not _is_placeholder(self.deepseek_api_key)

    @property
    def telegram_configured(self) -> bool:
        return not _is_placeholder(self.telegram_bot_token)

    @property
    def telegram_token_format_ok(self) -> bool:
        return bool(TELEGRAM_TOKEN_RE.match(self.telegram_bot_token))

    def validate(self) -> tuple[list[str], list[str]]:
        errors: list[str] = []
        warnings: list[str] = []
        if not self.telegram_configured:
            errors.append("TELEGRAM_BOT_TOKEN is missing or still a placeholder.")
        elif not self.telegram_token_format_ok:
            errors.append(
                "TELEGRAM_BOT_TOKEN has an invalid format. It must be "
                "<bot id>:<35-character secret>; copy it again from @BotFather."
            )
        if not self.deepseek_configured:
            warnings.append(
                "DEEPSEEK_API_KEY is missing or still a placeholder; AI chat and "
                "AI extraction are disabled, commands and deterministic parsing still work."
            )
        if not self.allowed_user_ids:
            warnings.append(
                "TELEGRAM_ALLOWED_USER_IDS is empty; every user is denied. "
                "Message the bot to see your ID, then add it to .env."
            )
        if not re.match(r"^([01]\d|2[0-3]):[0-5]\d$", self.daily_report_time):
            errors.append("DAILY_REPORT_TIME must be HH:MM in 24-hour local time.")
        if not re.match(r"^([01]\d|2[0-3]):[0-5]\d$", self.monthly_reminder_time):
            errors.append("MONTHLY_REMINDER_TIME must be HH:MM in 24-hour local time.")
        if not self.pricing_configured:
            warnings.append("Pricing not configured; cost estimates will show as unavailable.")
        if self.currency.upper() != "INR":
            warnings.append(f"Currency is {self.currency}; Finora defaults to INR.")
        return errors, warnings

    @classmethod
    def load(cls, env_path: Path | None = None) -> "Config":
        load_dotenv(env_path or (BASE_DIR / ".env"))
        raw_ids = _env("TELEGRAM_ALLOWED_USER_IDS")
        ids: set[int] = set()
        for part in raw_ids.replace(";", ",").split(","):
            part = part.strip()
            if part:
                try:
                    ids.add(int(part))
                except ValueError:
                    pass
        data_dir = Path(_env("DATA_DIR", str(BASE_DIR / "data")))
        if not data_dir.is_absolute():
            data_dir = BASE_DIR / data_dir
        output_dir = Path(_env("OUTPUT_DIR", str(data_dir / "output")))
        if not output_dir.is_absolute():
            output_dir = BASE_DIR / output_dir
        db_raw = _env("DB_PATH")
        if db_raw:
            db_path = Path(db_raw)
            if not db_path.is_absolute():
                db_path = BASE_DIR / db_path
        else:
            db_path = data_dir / "finora.db"
        effort = _env("DEEPSEEK_REASONING_EFFORT").lower()
        if effort not in {"low", "high", "max"}:
            effort = ""
        return cls(
            telegram_bot_token=_env("TELEGRAM_BOT_TOKEN"),
            deepseek_api_key=_env("DEEPSEEK_API_KEY"),
            deepseek_base_url=_env("DEEPSEEK_BASE_URL", "https://api.deepseek.com").rstrip("/"),
            deepseek_model=_env("DEEPSEEK_MODEL", "deepseek-flash"),
            allowed_user_ids=frozenset(ids),
            currency=_env("CURRENCY", "INR").upper(),
            timezone=_env("TIMEZONE", "Asia/Kolkata"),
            db_path=db_path,
            data_dir=data_dir,
            output_dir=output_dir,
            log_level=_env("LOG_LEVEL", "INFO").upper(),
            request_timeout=_float("REQUEST_TIMEOUT_SECONDS", 90.0),
            max_retries=max(0, _int("MAX_RETRIES", 2)),
            budgets=Budgets(
                system=_int("BUDGET_SYSTEM", 1100),
                core=_int("BUDGET_CORE", 400),
                active=_int("BUDGET_ACTIVE", 300),
                retrieved=_int("BUDGET_RETRIEVED", 500),
                recent=_int("BUDGET_RECENT", 1400),
                user=_int("BUDGET_USER", 1800),
                output=_int("BUDGET_OUTPUT", 900),
                total_input=_int("BUDGET_TOTAL_INPUT", 6000),
            ),
            compact_threshold=min(0.95, max(0.5, _float("COMPACT_THRESHOLD", 0.75))),
            recent_window=max(4, _int("RECENT_WINDOW_MESSAGES", 10)),
            compact_min_eligible=max(2, _int("COMPACT_MIN_ELIGIBLE", 6)),
            compact_cooldown=max(60, _int("COMPACT_COOLDOWN_SECONDS", 1800)),
            compact_transcript_tokens=max(1000, _int("COMPACT_TRANSCRIPT_TOKENS", 6000)),
            price_cache_hit=_optional_float("PRICE_CACHE_HIT_PER_MTOK"),
            price_cache_miss=_optional_float("PRICE_CACHE_MISS_PER_MTOK"),
            price_output=_optional_float("PRICE_OUTPUT_PER_MTOK"),
            daily_report_time=_env("DAILY_REPORT_TIME", "23:59"),
            daily_catchup=_bool("DAILY_CATCHUP", True),
            monthly_reminder=_bool("MONTHLY_REMINDER", True),
            monthly_reminder_time=_env("MONTHLY_REMINDER_TIME", "21:00"),
            enable_reactions=_bool("ENABLE_REACTIONS", True),
            fx_refresh=_bool("FX_REFRESH", True),
            enable_ai_parse=_bool("ENABLE_AI_PARSE", True),
            default_account=_env("DEFAULT_ACCOUNT", "Cash") or "Cash",
            deepseek_reasoning_effort=effort or None,
        )


def estimate_tokens(text: str) -> int:
    """Local estimate only; actual usage comes from the API when available."""
    if not text:
        return 0
    return max(1, (len(text) + 3) // 4)


def estimate_cost(config: Config, input_tokens: int | None, output_tokens: int | None,
                  cached_tokens: int | None, cache_miss_tokens: int | None) -> float | None:
    if not config.pricing_configured or input_tokens is None or output_tokens is None:
        return None
    cached = cached_tokens or 0
    miss = cache_miss_tokens if cache_miss_tokens is not None else max(0, input_tokens - cached)
    return (
        cached / 1_000_000 * config.price_cache_hit
        + miss / 1_000_000 * config.price_cache_miss
        + output_tokens / 1_000_000 * config.price_output
    )
