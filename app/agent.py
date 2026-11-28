"""Finora orchestrator: deterministic finance first, AI only where it adds value."""

from __future__ import annotations

import asyncio
import logging
import re
from dataclasses import dataclass, field, asdict
from datetime import date
from decimal import Decimal
from typing import Any

from . import files, fx
from .compaction import Compactor, CompactionError
from .config import Config
from .context import ContextEngine
from .dates import Period, month_period, resolve_period, today_local
from .db import Database
from .deepseek import DeepSeekClient, DeepSeekError
from .extract import extract_transaction, might_be_transaction
from .intents import classify
from .money import fmt, money, parse_amount
from .parser import ParsedTransaction, parse
from .reports import daily_text, period_text, table_text
from .service import FinanceService

log = logging.getLogger(__name__)


@dataclass
class Action:
    label: str
    data: str


@dataclass
class AgentReply:
    text: str
    actions: list[Action] = field(default_factory=list)
    file: files.FileResult | None = None
    reaction: str | None = None
    silent: bool = False
    parse_mode: str | None = None


class FinoraAgent:
    def __init__(self, config: Config, db: Database, client: DeepSeekClient):
        self.config = config
        self.db = db
        self.client = client
        self.finance = FinanceService(db, config.currency, config.timezone, config.default_account)
        self.compactor = Compactor(config, db, client)
        self._locks: dict[int, asyncio.Lock] = {}

    def _lock(self, chat_id: int) -> asyncio.Lock:
        if chat_id not in self._locks:
            self._locks[chat_id] = asyncio.Lock()
        return self._locks[chat_id]

    # ------------------------------------------------------------------ entry
    async def handle(self, chat_id: int, text: str, reply_context: str | None = None) -> AgentReply:
        text = (text or "").strip()
        if not text:
            return AgentReply("Send a transaction, a question or a report request.")
        async with self._lock(chat_id):
            conversation = self.db.ensure_conversation(chat_id)
            message_id = self.db.add_message(conversation["id"], chat_id, "user", text)
            try:
                reply = await self._route(chat_id, conversation, message_id, text, reply_context)
            except Exception:
                log.exception("Agent failed for chat %s", chat_id)
                reply = AgentReply(
                    "⚠️ Something went wrong while handling that. Your recorded transactions are safe. Please try again."
                )
            if reply.text:
                self.db.add_message(conversation["id"], chat_id, "assistant", reply.text[:4000])
            await self._maybe_compact(conversation)
            return reply

    async def _route(self, chat_id: int, conversation: Any, message_id: int,
                     text: str, reply_context: str | None) -> AgentReply:
        lower = text.lower().strip()
        if lower in {"/cancel", "cancel", "never mind", "forget it"}:
            self.db.clear_pending(chat_id)
            return AgentReply("Cancelled. Nothing was changed.")

        pending = self.db.get_pending(chat_id)
        if pending:
            resolved = await self._resolve_pending(chat_id, pending, text)
            if resolved is not None:
                return resolved

        if lower in {"help", "what can you do", "what can you do?", "commands",
                     "how do i use this", "how does this work"}:
            return AgentReply(self.help_text())
        if lower in {"hi", "hello", "hey", "yo", "good morning", "good afternoon",
                     "good evening"}:
            return AgentReply(
                "Hello. What are we tracking today?\n\n"
                "Tell me a transaction, ask about your balance, or request a report.",
                actions=[Action("💳 Balance", "report:today"),
                         Action("📊 This month", "report:month")],
            )
        if lower in {"thanks", "thank you", "thank you!", "thanks!"}:
            return AgentReply("Anytime. Your records are up to date.")

        if lower in {"yes", "yes please", "record it", "record anyway"}:
            pending = self.db.get_pending(chat_id)
            if pending and pending.get("kind") == "duplicate":
                self.db.clear_pending(chat_id)
                parsed = _from_payload(pending["payload"])
                if parsed:
                    return self._record(chat_id, parsed, allow_duplicate=True)
        if lower in {"no", "no thanks", "don't", "dont"}:
            pending = self.db.get_pending(chat_id)
            if pending and pending.get("kind") in {"duplicate", "delete_confirm"}:
                self.db.clear_pending(chat_id)
                return AgentReply("Okay, nothing changed.")
        accounts = self.db.get_accounts()
        intent = classify(text, self.config.timezone, accounts)

        if intent.name == "transaction":
            parsed = parse(text, accounts, self.config.timezone)
            if parsed is None:
                parsed = await self._ai_extract(text)
            if parsed is None:
                return await self._chat(conversation, message_id, text, reply_context)
            return self._record(chat_id, parsed)

        if intent.name == "undo":
            return AgentReply(self.finance.undo_last(), reaction="✅")

        if intent.name == "delete_txn":
            txn_id = int(intent.payload.get("id") or 0)
            row = self.db.get_transaction(txn_id)
            if not row:
                return AgentReply(f"I couldn't find transaction #{txn_id}.")
            self.db.set_pending(chat_id, "delete_confirm", {"id": txn_id},
                                f"Delete #{txn_id}?")
            return AgentReply(
                f"Delete #{txn_id} · {fmt(row['amount'], self.config.currency)} · {row['description']}?",
                actions=[Action("🗑️ Delete", f"del:yes:{txn_id}"), Action("Keep", "del:no")],
            )

        if intent.name == "edit_last":
            return AgentReply(self.finance.edit_last(
                str(intent.payload.get("field")), str(intent.payload.get("value"))
            ))

        if intent.name == "file":
            return await self._file(
                intent.period or resolve_period("this month", self.config.timezone),
                str(intent.payload.get("format")),
                str(intent.payload.get("kind")),
                str(intent.payload.get("style") or "standard"),
            )
        if intent.name == "set_budget":
            if not intent.value:
                self.db.set_pending(chat_id, "budget_category",
                                    {"amount": str(intent.amount), "month": intent.payload.get("month")},
                                    "Which expense category?")
                return AgentReply("Which expense category should this budget cover?")
            return AgentReply(self.finance.set_budget(
                intent.value, money(intent.amount), intent.payload.get("month")
            ))

        if intent.name == "show_budget":
            return AgentReply(self.finance.budget_text(category=intent.value))

        if intent.name == "goal_create":
            name = intent.value or "Savings goal"
            if not intent.amount:
                self.db.set_pending(chat_id, "goal_target", {"name": name}, "Target amount?")
                return AgentReply(f"What is the target amount for {name}?")
            return AgentReply(self.finance.create_goal(name, money(intent.amount)))

        if intent.name == "goal_contribute":
            goals = self.db.get_goals(include_done=True)
            target = (intent.value or "").lower()
            goal = next((g for g in goals if target and target in g["name"].lower()), None)
            if not goal and len(goals) == 1:
                goal = goals[0]
            if not goal:
                names = ", ".join(g["name"] for g in goals) or "none"
                return AgentReply(f"Which goal? Your goals: {names}.")
            if not intent.amount:
                self.db.set_pending(chat_id, "goal_amount", {"goal_id": int(goal["id"])},
                                    "Contribution amount?")
                return AgentReply(f"How much would you like to add to {goal['name']}?")
            return AgentReply(self.finance.contribute_goal(int(goal["id"]), money(intent.amount)))

        if intent.name == "show_goals":
            return AgentReply(self.finance.goals_text())

        if intent.name == "create_account":
            if not intent.value:
                return AgentReply("What should the account be called?")
            return AgentReply(self.finance.create_account(
                intent.value, str(intent.payload.get("kind") or "other")
            ))

        if intent.name == "set_opening":
            return AgentReply(self.finance.set_opening(intent.value, money(intent.amount)))

        if intent.name == "account_balance":
            return AgentReply(self.finance.account_text(intent.value or self.config.default_account))

        if intent.name == "balances":
            return AgentReply(self.finance.balances_text())

        if intent.name == "transactions":
            period = intent.period or resolve_period("this month", self.config.timezone)
            text_reply = self.finance.transactions_text(period, intent.value, limit=20)
            actions = []
            if period:
                actions.append(Action("📄 Export CSV", f"file:csv:transactions:{period.start}:{period.end}"))
            return AgentReply(text_reply, actions=actions)

        if intent.name == "report":
            period = intent.period or resolve_period("this month", self.config.timezone)
            return self._report(period, table=bool(intent.payload.get("table")))

        if intent.name in {"advice", "chat"}:
            parsed = await self._ai_extract(text) if might_be_transaction(text) else None
            if parsed:
                return self._record(chat_id, parsed)
            return await self._chat(conversation, message_id, text, reply_context)

        return await self._chat(conversation, message_id, text, reply_context)

    # ------------------------------------------------------------- financial
    def _record(self, chat_id: int, parsed: ParsedTransaction,
                allow_duplicate: bool = False) -> AgentReply:
        parsed = self._to_inr(parsed)
        if not parsed.amount or money(parsed.amount) <= 0:
            parsed.missing = list(dict.fromkeys((parsed.missing or []) + ["amount"]))
            self.db.set_pending(chat_id, "clarify_amount", _payload(parsed),
                                f"Amount for {parsed.description.lower()}?")
            label = parsed.description.lower() if parsed.description else "this transaction"
            return AgentReply(f"How much was {label}?")
        if parsed.type == "transfer":
            source = self.db.get_account(parsed.account) if parsed.account else None
            target = self.db.get_account(parsed.to_account) if parsed.to_account else None
            options = ", ".join(a["name"] for a in self.db.get_accounts())
            if not source:
                self.db.set_pending(
                    chat_id, "clarify_source", _payload(parsed),
                    "Which account did the money leave?",
                )
                return AgentReply(f"Which account did the money leave? Available: {options}.")
            if not target or int(target["id"]) == int(source["id"]):
                self.db.set_pending(
                    chat_id, "clarify_transfer",
                    _payload(parsed),
                    "Which account did you transfer to?",
                )
                return AgentReply(f"Which account did you transfer to? Available: {options}.")
        result = self.finance.record(parsed, allow_duplicate=allow_duplicate)
        if result.needs_confirmation:
            self.db.set_pending(chat_id, "duplicate", _payload(parsed), "Record duplicate?")
            return AgentReply(
                result.text,
                actions=[Action("Record anyway", "dup:yes"), Action("Cancel", "dup:no")],
            )
        if result.txn_id:
            return AgentReply(
                result.text,
                actions=[Action("↩️ Undo", f"undo:{result.txn_id}"),
                         Action("📊 Today", "report:today")],
                reaction="✅",
            )
        return AgentReply(result.text)

    def _to_inr(self, parsed: ParsedTransaction) -> ParsedTransaction:
        code = (parsed.currency or "").upper()
        if not code or code == self.config.currency.upper() or not parsed.amount:
            return parsed
        converted = fx.convert(money(parsed.amount), code, self.config.data_dir)
        if converted is None:
            return parsed
        inr_amount, rate = converted
        parsed.description = (
            f"{code} {parsed.amount.normalize():f} at {rate:.2f} · {parsed.description}"
        )[:140]
        parsed.amount = inr_amount
        parsed.currency = None
        return parsed

    def _report(self, period: Period, table: bool = False) -> AgentReply:
        title = None
        if table:
            text = table_text(self.db, period, self.config.currency, title)
            actions = [Action("📄 PDF", f"file:pdf:report:{period.start}:{period.end}")]
            return AgentReply(text, actions=actions, parse_mode="HTML")
        if period.days == 1:
            text = daily_text(self.db, self.config.currency, period.start, self.config.timezone)
        else:
            text = period_text(self.db, period, self.config.currency, title)
        actions = [
            Action("📄 PDF", f"file:pdf:report:{period.start}:{period.end}"),
            Action("📄 CSV", f"file:csv:transactions:{period.start}:{period.end}"),
        ]
        if period.days <= 1:
            actions.append(Action("📅 This week", "report:week"))
        else:
            actions.append(Action("📈 This month", "report:month"))
        return AgentReply(text, actions=actions)

    async def _file(self, period: Period, fmt: str, kind: str,
                    style: str = "standard") -> AgentReply:
        # File creation is deterministic and blocking CPU/disk work.
        try:
            result = await asyncio.to_thread(
                files.generate, self.db, self.config, fmt, kind, period, style
            )
        except files.FileError as exc:
            return AgentReply(f"⚠️ {exc}")
        except Exception:
            log.exception("File generation failed")
            return AgentReply("⚠️ I couldn't create that file. Try a smaller range or another format.")
        self.db.record_file(f"{kind}:{fmt}", str(result.path))
        actions = [
            Action("📄 Monthly PDF", "file:pdf:report:month"),
            Action("📦 This range XLSX", f"file:xlsx:transactions:{period.start}:{period.end}"),
        ]
        return AgentReply(result.caption, actions=actions, file=result)

    # --------------------------------------------------------------- pending
    async def _resolve_pending(self, chat_id: int, pending: dict[str, Any], text: str) -> AgentReply | None:
        kind = pending.get("kind")
        payload = pending.get("payload") or {}
        lower = text.lower().strip()
        if kind == "clarify_amount":
            amount = parse_amount(text)
            if amount is None:
                self.db.clear_pending(chat_id)
                return None
            parsed = _from_payload({**payload, "amount": str(amount), "missing": []})
            self.db.clear_pending(chat_id)
            if parsed is None:
                return AgentReply("I couldn't rebuild that transaction. Please send it again in one line.")
            return self._record(chat_id, parsed)
        if kind == "clarify_source":
            account = self.db.get_account(text)
            if not account:
                account = self.db.get_account(re.sub(r"\b(my|the|account)\b", "", lower).strip())
            if not account:
                create = re.match(r"create\s+(?:an?\s+)?(?:account\s+)?(?:called\s+|named\s+)?(.+)$", lower)
                if create:
                    name = create.group(1).strip(" .").title()
                    if not self.db.get_account(name):
                        self.db.create_account(name)
                    account = self.db.get_account(name)
            if not account:
                options = ", ".join(a["name"] for a in self.db.get_accounts())
                return AgentReply(
                    f"I don't see that account. Available: {options}. "
                    "Reply with an account name, or say: create <name>."
                )
            parsed = _from_payload({**payload, "account": account["name"], "missing": []})
            self.db.clear_pending(chat_id)
            return self._record(chat_id, parsed) if parsed else AgentReply("Please send the transfer again.")
        if kind == "clarify_transfer":
            account = self.db.get_account(text)
            if not account:
                account = self.db.get_account(re.sub(r"\b(my|the|account)\b", "", lower).strip())
            if not account:
                create = re.match(r"create\s+(?:an?\s+)?(?:account\s+)?(?:called\s+|named\s+)?(.+)$", lower)
                if create:
                    name = create.group(1).strip(" .").title()
                    account = self.db.get_account(name) or self.db.get_account(
                        self.db.create_account(name)
                    )
            if not account:
                options = ", ".join(a["name"] for a in self.db.get_accounts())
                return AgentReply(
                    f"I don't see that account. Available: {options}. "
                    "Reply with an account name, or say: create <name>."
                )
            parsed = _from_payload({**payload, "to_account": account["name"], "missing": []})
            self.db.clear_pending(chat_id)
            return self._record(chat_id, parsed) if parsed else AgentReply("Please send the transfer again.")
        if kind == "duplicate":
            if lower in {"yes", "record it", "record anyway", "y", "ok"}:
                self.db.clear_pending(chat_id)
                parsed = _from_payload(payload)
                return self._record(chat_id, parsed, allow_duplicate=True) if parsed else AgentReply("Please send it again.")
            if lower in {"no", "cancel", "n"}:
                self.db.clear_pending(chat_id)
                return AgentReply("Okay, nothing changed.")
            self.db.clear_pending(chat_id)
            return None
        if kind == "delete_confirm":
            if lower in {"yes", "delete", "confirm", "y", "ok"}:
                self.db.clear_pending(chat_id)
                return AgentReply(self.finance.delete_transaction(int(payload.get("id"))))
            if lower in {"no", "cancel", "keep", "n"}:
                self.db.clear_pending(chat_id)
                return AgentReply("Kept the transaction.")
            self.db.clear_pending(chat_id)
            return None
        if kind == "budget_category":
            category = text.strip().title()
            self.db.clear_pending(chat_id)
            return AgentReply(self.finance.set_budget(
                category, money(payload.get("amount")), payload.get("month")
            ))
        if kind == "goal_target":
            amount = parse_amount(text)
            if amount is None:
                self.db.clear_pending(chat_id)
                return None
            self.db.clear_pending(chat_id)
            return AgentReply(self.finance.create_goal(str(payload.get("name") or "Savings goal"), amount))
        if kind == "goal_amount":
            amount = parse_amount(text)
            if amount is None:
                self.db.clear_pending(chat_id)
                return None
            self.db.clear_pending(chat_id)
            return AgentReply(self.finance.contribute_goal(int(payload.get("goal_id")), amount))
        return None

    # ------------------------------------------------------------------- AI
    async def _ai_extract(self, text: str) -> ParsedTransaction | None:
        if not self.config.enable_ai_parse or not self.config.deepseek_configured:
            return None
        parsed = await extract_transaction(self.client, self.config, self.db, text)
        if parsed and parsed.missing and "transfer_accounts" in parsed.missing:
            return None
        return parsed

    async def _chat(self, conversation: Any, message_id: int, text: str,
                    reply_context: str | None) -> AgentReply:
        if not self.config.deepseek_configured:
            return AgentReply(
                "I can record transactions and produce reports without AI, but conversation needs "
                "DEEPSEEK_API_KEY configured.\n\nTry: Spent 250 on groceries. Or: /month."
            )
        pending = self.db.get_pending(int(conversation["chat_id"]))
        context = ContextEngine(
            self.config, self.db, self.finance.financial_context()
        ).build(
            conversation, message_id, text,
            mode="advice" if re.search(r"\b(how|should|plan|save|budget|advice|habit)\b", text.lower()) else "chat",
            pending=(pending or {}).get("question") if pending else None,
            extra_note=f"Replying to: {reply_context[:400]}" if reply_context else None,
        )
        try:
            answer = await self.client.chat(
                context.messages,
                max_tokens=self.config.budgets.output,
                temperature=0.6,
                request_type="chat",
                conversation_id=int(conversation["id"]),
                est_input_tokens=context.estimated_input_tokens,
            )
        except DeepSeekError as exc:
            log.warning("AI chat unavailable: %s", exc)
            return AgentReply(
                "⚠️ I couldn't reach the AI just now. Your financial data is safe and unchanged. "
                "Try again, or use /month, /balance or a transaction message."
            )
        return AgentReply(clean_style(answer))

    async def _maybe_compact(self, conversation: Any) -> None:
        try:
            conversation = self.db.ensure_conversation(int(conversation["chat_id"]))
            if self.compactor.needs_compaction(conversation):
                await self.compactor.compact(conversation)
        except CompactionError:
            pass
        except Exception:
            log.exception("Compaction check failed (non-fatal).")

    # ------------------------------------------------------------- callbacks
    async def callback(self, chat_id: int, data: str) -> AgentReply:
        parts = (data or "").split(":")
        if parts[0] == "undo":
            if len(parts) > 1 and parts[1] != "last":
                return AgentReply(self.finance.delete_transaction(int(parts[1])))
            return AgentReply(self.finance.undo_last())
        if parts[0] == "dup":
            pending = self.db.get_pending(chat_id)
            if not pending or pending.get("kind") != "duplicate":
                return AgentReply("That confirmation has expired. Nothing was recorded twice.")
            self.db.clear_pending(chat_id)
            if parts[1] == "yes":
                parsed = _from_payload(pending.get("payload") or {})
                return self._record(chat_id, parsed, allow_duplicate=True) if parsed else AgentReply("Please send it again.")
            return AgentReply("Okay, nothing changed.")
        if parts[0] == "del":
            self.db.clear_pending(chat_id)
            if parts[1] == "yes":
                return AgentReply(self.finance.delete_transaction(int(parts[2])), reaction="🗑️")
            return AgentReply("Kept the transaction.")
        if parts[0] == "report":
            period = self._callback_period(parts[1] if len(parts) > 1 else "month")
            return self._report(period)
        if parts[0] == "file" and len(parts) >= 3:
            fmt, kind = parts[1], parts[2]
            if len(parts) >= 5:
                period = Period(date.fromisoformat(parts[3]), date.fromisoformat(parts[4]), "Selected period")
            else:
                period = self._callback_period(parts[3] if len(parts) > 3 else "month")
            return await self._file(period, fmt, kind)
        return AgentReply("That button is no longer active.")

    def _callback_period(self, token: str) -> Period:
        if token == "today":
            day = today_local(self.config.timezone)
            return Period(day, day, "Today")
        if token in {"week", "month", "year"}:
            return resolve_period(f"this {token}", self.config.timezone)
        try:
            year, month = token.split("-")
            return month_period(int(year), int(month))
        except Exception:
            return resolve_period("this month", self.config.timezone)

    # ---------------------------------------------------------------- commands
    def start_text(self) -> str:
        return (
            "👋 I'm Finora, your private financial assistant.\n\n"
            "Talk to me naturally. I can record transactions, track accounts, build reports, "
            "watch budgets and savings goals, and create files.\n\n"
            "Try:\n"
            "• Spent 250 on groceries\n"
            "• Received 5000 from my client\n"
            "• How much did I spend this week?\n"
            "• Create my November PDF report\n\n"
            "Your financial data stays in your local database."
        )

    def help_text(self) -> str:
        return (
            "Finora works best in plain language.\n\n"
            "Record\n"
            "• Spent 250 on groceries\n"
            "• Received 5000 from my client\n"
            "• Transferred 1000 from cash to bank\n"
            "• Refund 300 for the headphones\n\n"
            "Ask\n"
            "• How much money do I have?\n"
            "• What did I spend on food this month?\n"
            "• Give me my weekly report\n"
            "• How can I save better?\n\n"
            "Files\n"
            "• Create my November PDF report\n"
            "• Export my transactions as Excel\n\n"
            "Commands\n"
            "/today · /week · /month · /balance · /accounts\n"
            "/transactions · /budget · /budgets · /goals · /export\n"
            "/usage · /usage_week · /usage_month · /settings\n"
            "/reset clears conversation context, never financial records."
        )

    def settings_text(self) -> str:
        return (
            "⚙️ Finora settings\n\n"
            f"Currency: {self.config.currency}\n"
            f"Timezone: {self.config.timezone}\n"
            f"Daily report: {self.config.daily_report_time}\n"
            f"Model: {self.config.deepseek_model}\n"
            f"AI chat: {'ready' if self.config.deepseek_configured else 'not configured'}\n"
            f"Allowlisted users: {len(self.config.allowed_user_ids)}\n"
            f"Database: {self.config.db_path}"
        )

    async def daily(self, day: date | None = None) -> str:
        return daily_text(self.db, self.config.currency, day, self.config.timezone)

    def report(self, period: Period) -> AgentReply:
        return self._report(period)

    async def export(self, period: Period, fmt: str = "csv",
                     kind: str = "transactions") -> AgentReply:
        return await self._file(period, fmt, kind)


# ------------------------------------------------------------------- helpers
def clean_style(text: str) -> str:
    """Telegram-safe plain text. No accidental markdown emphasis."""
    text = (text or "").strip()
    text = re.sub(r"\*\*(.+?)\*\*", r"\1", text, flags=re.S)
    text = re.sub(r"(?<!\*)\*(?!\s)(.+?)(?<!\s)\*(?!\*)", r"\1", text, flags=re.S)
    text = re.sub(r"__(.+?)__", r"\1", text, flags=re.S)
    text = re.sub(r"^#{1,6}\s*", "", text, flags=re.M)
    text = re.sub(r"^\s*[-*]\s+", "• ", text, flags=re.M)
    text = re.sub(r"\]\((https?://[^)]+)\)", r" (\1)", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def _payload(parsed: ParsedTransaction) -> dict[str, Any]:
    data = asdict(parsed)
    data["amount"] = str(parsed.amount) if parsed.amount is not None else None
    data["when"] = parsed.when.isoformat() if parsed.when else None
    return data


def _from_payload(payload: dict[str, Any]) -> ParsedTransaction | None:
    try:
        missing = [m for m in (payload.get("missing") or []) if m != "amount"]
        if not payload.get("amount"):
            missing.append("amount")
        return ParsedTransaction(
            type=str(payload.get("type") or "expense"),
            amount=money(payload["amount"]) if payload.get("amount") else None,
            description=str(payload.get("description") or "Transaction"),
            category=payload.get("category"),
            account=payload.get("account"),
            to_account=payload.get("to_account"),
            when=date.fromisoformat(payload["when"]) if payload.get("when") else None,
            time=payload.get("time"),
            merchant=payload.get("merchant"),
            currency=payload.get("currency"),
            missing=list(dict.fromkeys(missing)),
        )
    except Exception:
        return None
