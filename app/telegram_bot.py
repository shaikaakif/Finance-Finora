"""Finora Telegram interface: private, conversational and status-aware."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import re
from pathlib import Path
from typing import Any, Awaitable, Callable

from telegram import (InlineKeyboardButton, InlineKeyboardMarkup, Update)
from telegram.constants import ChatAction
from telegram.error import BadRequest, NetworkError, TelegramError
from telegram.ext import (Application, CallbackQueryHandler, CommandHandler,
                          ContextTypes, MessageHandler, filters)

from .agent import Action, AgentReply, FinoraAgent
from .config import Config
from .dates import resolve_period
from .db import Database
from .usage import monthly_report, usage_report, weekly_report

log = logging.getLogger(__name__)

MESSAGE_LIMIT = 3800
CAPTION_LIMIT = 1000


def is_authorized(update: Update, config: Config) -> bool:
    user = update.effective_user
    chat = update.effective_chat
    if user is None or chat is None:
        return False
    if chat.type != "private":
        return False
    return user.id in config.allowed_user_ids


async def _deny(update: Update) -> None:
    if update.effective_chat and update.effective_chat.type == "private":
        user = update.effective_user
        with contextlib.suppress(TelegramError):
            await update.effective_chat.send_message(
                "🔒 This is a private financial assistant.\n\n"
                f"Your Telegram user ID: {user.id if user else 'unknown'}\n"
                "Add it to TELEGRAM_ALLOWED_USER_IDS in .env, restart Finora, "
                "and send /start again."
            )


def authorized(func: Callable[..., Awaitable[Any]]) -> Callable[..., Awaitable[Any]]:
    async def wrapper(update: Update, context: ContextTypes.DEFAULT_TYPE) -> Any:
        config: Config = context.application.bot_data["config"]
        if not is_authorized(update, config):
            log.warning("Blocked unauthorized Telegram user %s",
                        getattr(update.effective_user, "id", "?"))
            await _deny(update)
            return None
        return await func(update, context)
    return wrapper


# --------------------------------------------------------------- status UX
class StatusTicker:
    """One editable status message, delayed so quick replies do not spam."""

    def __init__(self, target: Any, statuses: list[str], delay: float = 0.7,
                 interval: float = 3.0):
        self.target = target
        self.statuses = statuses or ["🧠 Working on it..."]
        self.delay = delay
        self.interval = interval
        self.message = None
        self.task: asyncio.Task | None = None

    async def start(self) -> None:
        self.task = asyncio.create_task(self._run())

    async def _run(self) -> None:
        try:
            await asyncio.sleep(self.delay)
            self.message = await self.target.reply_text(self.statuses[0])
            index = 1
            while True:
                await asyncio.sleep(self.interval)
                text = self.statuses[min(index, len(self.statuses) - 1)]
                index += 1
                with contextlib.suppress(TelegramError):
                    await self.message.edit_text(text)
        except asyncio.CancelledError:
            raise
        except TelegramError:
            log.debug("Status message could not be sent or updated.")

    async def finish(self) -> None:
        if self.task:
            self.task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self.task
        if self.message:
            with contextlib.suppress(TelegramError):
                await self.message.delete()


def status_plan(text: str) -> list[str] | None:
    lower = (text or "").lower()
    if lower.startswith(("/start", "/help", "/whoami", "/settings", "/reset", "/usage")):
        return None
    if re.search(r"\b(pdf|csv|xlsx|excel|docx|export|download|file)\b", lower):
        return [
            "🔎 Checking your financial records...",
            "📊 Calculating your report...",
            "📄 Generating your file...",
            "📦 Preparing your download...",
        ]
    if re.search(r"^(spent|paid|bought|purchased|received|earned|transferred|refunded)\b", lower) or (
        re.search(r"\b(spent|paid|bought|received|earned|transfer|refund)\b", lower)
        and re.search(r"₹|rs\.?|\b\d+\b", lower)
        and not lower.startswith("how much")
    ):
        return [
            "🧠 Understanding your transaction...",
            "🧾 Recording it safely...",
            "✅ Updating your balances...",
        ]
    if re.search(r"\b(week|month|report|summary|spent|spending|income|balance|accounts?)\b", lower):
        return [
            "🔎 Analysing your financial data...",
            "📊 Calculating your report...",
            "✍️ Preparing your response...",
        ]
    return ["🧠 Thinking through your request...", "✍️ Preparing your response..."]


async def react(message: Any, emoji: str) -> None:
    with contextlib.suppress(TelegramError, AttributeError):
        await message.set_reaction(emoji)


# ------------------------------------------------------------ message split
def split_message(text: str, limit: int = MESSAGE_LIMIT) -> list[str]:
    """Split into readable Telegram messages; short text stays one message."""
    text = (text or "").replace("\r\n", "\n").strip()
    if not text:
        return []
    if len(text) <= limit:
        soft = _soft_sections(text, limit)
        return soft if len(soft) > 1 else [text]

    blocks = re.split(r"\n{2,}", text)
    chunks: list[str] = []
    current = ""
    for block in blocks:
        block = block.strip("\n")
        if not block:
            continue
        if len(block) > limit:
            if current:
                chunks.append(current.strip())
                current = ""
            chunks.extend(_split_block(block, limit))
            continue
        candidate = f"{current}\n\n{block}" if current else block
        if len(candidate) <= limit:
            current = candidate
        else:
            chunks.append(current.strip())
            current = block
    if current:
        chunks.append(current.strip())
    return [chunk for chunk in chunks if chunk]


def _soft_sections(text: str, limit: int) -> list[str]:
    """Long, multi-section replies become a few natural consecutive messages."""
    if len(text) < 700:
        return [text]
    blocks = [b.strip() for b in re.split(r"\n{2,}", text) if b.strip()]
    if len(blocks) < 3:
        return [text]
    target = max(350, min(1000, len(text) // 2))
    chunks: list[str] = []
    current = ""
    for block in blocks:
        candidate = f"{current}\n\n{block}" if current else block
        if current and (len(candidate) > limit or len(current) >= target):
            chunks.append(current)
            current = block
        else:
            current = candidate
    if current:
        chunks.append(current)
    if len(chunks) > 1 and len(chunks[-1]) < 120:
        merged = f"{chunks[-2]}\n\n{chunks[-1]}"
        if len(merged) <= limit:
            chunks[-2:] = [merged]
    return chunks if len(chunks) > 1 else [text]


def _split_block(block: str, limit: int) -> list[str]:
    if block.count("```") >= 2 and block.startswith("```"):
        first_line_end = block.find("\n")
        fence = block[:first_line_end + 1] if first_line_end > 0 else "```\n"
        body = block[len(fence):]
        if body.rstrip().endswith("```"):
            body = body.rstrip()[:-3]
        inner_limit = max(200, limit - len(fence) - 5)
        parts = _pack_lines(body.strip("\n").splitlines(), inner_limit)
        return [f"{fence}{part}\n```" for part in parts if part.strip()]
    return _pack_lines(block.splitlines(), limit)


def _pack_lines(lines: list[str], limit: int) -> list[str]:
    chunks: list[str] = []
    current: list[str] = []
    used = 0
    for line in lines:
        if len(line) > limit:
            if current:
                chunks.append("\n".join(current).strip())
                current, used = [], 0
            chunks.extend(_split_long_line(line, limit))
            continue
        cost = len(line) + (1 if current else 0)
        if used + cost > limit:
            chunks.append("\n".join(current).strip())
            current, used = [line], len(line)
        else:
            current.append(line)
            used += cost
    if current:
        chunks.append("\n".join(current).strip())
    return [c for c in chunks if c]


def _split_long_line(line: str, limit: int) -> list[str]:
    sentences = re.split(r"(?<=[.!?])\s+", line)
    chunks: list[str] = []
    current = ""
    for sentence in sentences:
        if len(sentence) > limit:
            if current:
                chunks.append(current.strip())
                current = ""
            words = sentence.split(" ")
            piece = ""
            for word in words:
                if len(piece) + len(word) + 1 > limit:
                    chunks.append(piece.strip())
                    piece = word
                else:
                    piece = f"{piece} {word}".strip()
            if piece:
                chunks.append(piece.strip())
            continue
        candidate = f"{current} {sentence}".strip()
        if len(candidate) <= limit:
            current = candidate
        else:
            if current:
                chunks.append(current.strip())
            current = sentence
    if current:
        chunks.append(current.strip())
    return chunks


# --------------------------------------------------------------- delivery
def keyboard(actions: list[Action]) -> InlineKeyboardMarkup | None:
    rows: list[list[InlineKeyboardButton]] = []
    row: list[InlineKeyboardButton] = []
    for action in actions:
        if not action.data or len(action.data) > 64:
            continue
        row.append(InlineKeyboardButton(action.label, callback_data=action.data))
        if len(row) == 2:
            rows.append(row)
            row = []
    if row:
        rows.append(row)
    return InlineKeyboardMarkup(rows) if rows else None


def _safe_file(reply: AgentReply, config: Config) -> Path:
    path = reply.file.path.resolve()
    root = Path(config.output_dir).expanduser().resolve()
    if root not in path.parents or not path.exists():
        raise FileNotFoundError("Generated file is outside the output directory.")
    if path.stat().st_size > 49 * 1024 * 1024:
        raise ValueError("File is too large for Telegram.")
    return path


async def deliver(target: Any, reply: AgentReply, config: Config) -> None:
    markup = keyboard(reply.actions)
    if reply.file:
        try:
            path = _safe_file(reply, config)
            with path.open("rb") as handle:
                await target.reply_document(
                    document=handle,
                    filename=path.name,
                    caption=reply.text[:CAPTION_LIMIT],
                    reply_markup=markup,
                    write_timeout=120,
                )
            return
        except (TelegramError, OSError, ValueError) as exc:
            log.warning("File delivery failed: %s", type(exc).__name__)
            await target.reply_text("⚠️ I generated the file but couldn't deliver it. Please try again.")
            return
    chunks = split_message(reply.text)
    if not chunks:
        return
    for index, chunk in enumerate(chunks):
        last = index == len(chunks) - 1
        if index == 0:
            await target.reply_text(chunk, reply_markup=markup if last else None,
                                    parse_mode=reply.parse_mode)
        else:
            await target.get_bot().send_message(
                chat_id=target.chat_id, text=chunk,
                reply_markup=markup if last else None,
                parse_mode=reply.parse_mode,
            )


# ---------------------------------------------------------------- handlers
async def _run_agent(update: Update, context: ContextTypes.DEFAULT_TYPE,
                     text: str) -> None:
    config: Config = context.application.bot_data["config"]
    agent: FinoraAgent = context.application.bot_data["agent"]
    message = update.effective_message
    if message is None:
        return
    plan = status_plan(text)
    ticker = StatusTicker(message, plan) if plan else None
    if config.enable_reactions:
        await react(message, "👀")
    if ticker:
        await ticker.start()
    try:
        with contextlib.suppress(TelegramError):
            await message.chat.send_action(ChatAction.TYPING)
        reply_context = None
        if message.reply_to_message and message.reply_to_message.text:
            reply_context = message.reply_to_message.text[:600]
        reply = await agent.handle(message.chat_id, text, reply_context)
    except Exception:
        log.exception("Unhandled message failure")
        reply = AgentReply("⚠️ I couldn't finish that. Your data is safe. Please try again.")
    finally:
        if ticker:
            await ticker.finish()
    await deliver(message, reply, config)
    if config.enable_reactions:
        await react(message, reply.reaction or "👍")


@authorized
async def cmd_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    agent: FinoraAgent = context.application.bot_data["agent"]
    markup = keyboard([Action("💳 Balance", "report:today"),
                       Action("📊 This month", "report:month"),
                       Action("❓ Help", "hint:help")])
    await update.effective_message.reply_text(agent.start_text(), reply_markup=markup)


@authorized
async def cmd_help(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    agent: FinoraAgent = context.application.bot_data["agent"]
    markup = keyboard([Action("📊 This month", "report:month"),
                       Action("📄 Monthly PDF", "file:pdf:report:month")])
    await update.effective_message.reply_text(agent.help_text(), reply_markup=markup)


@authorized
async def cmd_whoami(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    config: Config = context.application.bot_data["config"]
    user = update.effective_user
    await update.effective_message.reply_text(
        "🪪 Identity\n\n"
        f"Telegram ID: {user.id}\n"
        f"Chat ID: {update.effective_chat.id}\n"
        f"Currency: {config.currency}\n"
        f"Timezone: {config.timezone}\n"
        "Access: authorized"
    )


@authorized
async def cmd_add(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    text = " ".join(context.args or []).strip()
    if not text:
        await update.effective_message.reply_text(
            "Send the transaction naturally, for example:\n"
            "Spent 250 on groceries\n"
            "Received 5000 from my client"
        )
        return
    await _run_agent(update, context, text)


@authorized
async def cmd_period(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    config: Config = context.application.bot_data["config"]
    agent: FinoraAgent = context.application.bot_data["agent"]
    command = update.effective_message.text.split()[0].split("@")[0]
    token = {"today": "today", "week": "this week", "month": "this month"}.get(
        command.lstrip("/"), "this month"
    )
    period = resolve_period(token, config.timezone, default="month")
    message = update.effective_message
    ticker = StatusTicker(message, ["🔎 Analysing your financial data...",
                                    "📊 Calculating your report..."])
    await ticker.start()
    try:
        reply = agent.report(period)
    finally:
        await ticker.finish()
    await deliver(message, reply, config)


@authorized
async def cmd_report(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    config: Config = context.application.bot_data["config"]
    agent: FinoraAgent = context.application.bot_data["agent"]
    phrase = " ".join(context.args or []).strip() or "this month"
    period = resolve_period(phrase, config.timezone, default="month")
    message = update.effective_message
    ticker = StatusTicker(message, ["🔎 Analysing your financial data...",
                                    "📊 Calculating your report...",
                                    "✍️ Preparing your response..."])
    await ticker.start()
    try:
        reply = agent.report(period)
    finally:
        await ticker.finish()
    await deliver(message, reply, config)


@authorized
async def cmd_balance(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await _run_agent(update, context, "show my account balances")


@authorized
async def cmd_transactions(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    args = " ".join(context.args or []).strip()
    await _run_agent(update, context, f"transactions {args}".strip())


@authorized
async def cmd_budget(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    args = " ".join(context.args or []).strip()
    await _run_agent(update, context, f"budget {args}".strip() if args else "show my budgets")


@authorized
async def cmd_goals(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await _run_agent(update, context, "show my savings goals")


@authorized
async def cmd_export(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    config: Config = context.application.bot_data["config"]
    agent: FinoraAgent = context.application.bot_data["agent"]
    args = " ".join(context.args or []).strip()
    lower = args.lower()
    fmt = next((f for f in ("pdf", "csv", "xlsx", "docx", "md", "txt") if f in lower), "csv")
    kind = "report" if ("report" in lower or fmt in {"pdf", "docx"}) else "transactions"
    period = resolve_period(args or "this month", config.timezone, default="month")
    message = update.effective_message
    ticker = StatusTicker(message, ["🔎 Checking your financial records...",
                                    "📄 Generating your file...",
                                    "📦 Preparing your download..."])
    await ticker.start()
    try:
        reply = await agent.export(period, fmt, kind)
    finally:
        await ticker.finish()
    await deliver(message, reply, config)


@authorized
async def cmd_usage(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    db: Database = context.application.bot_data["db"]
    config: Config = context.application.bot_data["config"]
    command = update.effective_message.text.split()[0].split("@")[0].lstrip("/")
    text = {"usage_week": weekly_report, "usage_month": monthly_report}.get(command, usage_report)(db)
    await update.effective_message.reply_text(f"{text}\n\nModel: {config.deepseek_model}")


@authorized
async def cmd_settings(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    agent: FinoraAgent = context.application.bot_data["agent"]
    await update.effective_message.reply_text(agent.settings_text())


@authorized
async def cmd_reset(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    db: Database = context.application.bot_data["db"]
    chat_id = update.effective_chat.id
    db.reset_conversation(chat_id)
    db.clear_pending(chat_id)
    await update.effective_message.reply_text(
        "🧠 Conversation context reset. Your accounts, transactions, budgets and goals are untouched."
    )


@authorized
async def cmd_unknown(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await update.effective_message.reply_text(
        "I don't use that command. Just tell me what you need, or use /help."
    )


@authorized
async def on_text(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    message = update.effective_message
    if message is None or not message.text:
        return
    await _run_agent(update, context, message.text.strip())


@authorized
async def on_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    message = query.message
    config: Config = context.application.bot_data["config"]
    agent: FinoraAgent = context.application.bot_data["agent"]
    await query.answer()
    data = query.data or ""
    if data == "hint:help":
        await message.reply_text(agent.help_text())
        return
    plan = ["🔎 Working on it...", "📊 Preparing your response..."]
    if data.startswith("file:"):
        plan = ["🔎 Checking your financial records...", "📄 Generating your file...",
                "📦 Preparing your download..."]
    ticker = StatusTicker(message, plan)
    await ticker.start()
    try:
        reply = await agent.callback(update.effective_chat.id, data)
    except Exception:
        log.exception("Callback failed")
        reply = AgentReply("⚠️ That action didn't complete. Nothing was changed twice.")
    finally:
        await ticker.finish()
    await deliver(message, reply, config)


async def on_error(update: object, context: ContextTypes.DEFAULT_TYPE) -> None:
    error = context.error
    log.error("Telegram update failed: %s", type(error).__name__)
    if isinstance(error, (BadRequest, NetworkError, TelegramError)):
        log.debug("Telegram error detail: %s", str(error)[:300])


def build_application(config: Config, db: Database, agent: FinoraAgent) -> Application:
    application = Application.builder().token(config.telegram_bot_token).build()
    application.bot_data.update({"config": config, "db": db, "agent": agent})
    application.add_handler(CommandHandler("start", cmd_start))
    application.add_handler(CommandHandler("help", cmd_help))
    application.add_handler(CommandHandler("whoami", cmd_whoami))
    application.add_handler(CommandHandler("add", cmd_add))
    application.add_handler(CommandHandler("today", cmd_period))
    application.add_handler(CommandHandler("week", cmd_period))
    application.add_handler(CommandHandler("weekly", cmd_period))
    application.add_handler(CommandHandler("month", cmd_period))
    application.add_handler(CommandHandler("monthly", cmd_period))
    application.add_handler(CommandHandler("report", cmd_report))
    application.add_handler(CommandHandler("balance", cmd_balance))
    application.add_handler(CommandHandler("accounts", cmd_balance))
    application.add_handler(CommandHandler("transactions", cmd_transactions))
    application.add_handler(CommandHandler("budget", cmd_budget))
    application.add_handler(CommandHandler("budgets", cmd_budget))
    application.add_handler(CommandHandler("goals", cmd_goals))
    application.add_handler(CommandHandler("export", cmd_export))
    application.add_handler(CommandHandler("usage", cmd_usage))
    application.add_handler(CommandHandler("usage_week", cmd_usage))
    application.add_handler(CommandHandler("usage_month", cmd_usage))
    application.add_handler(CommandHandler("settings", cmd_settings))
    application.add_handler(CommandHandler("reset", cmd_reset))
    application.add_handler(CallbackQueryHandler(on_callback))
    application.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, on_text))
    application.add_handler(MessageHandler(filters.COMMAND, cmd_unknown))
    application.add_error_handler(on_error)
    return application
