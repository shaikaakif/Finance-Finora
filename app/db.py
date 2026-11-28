"""SQLite storage for Finora: financial truth, memory, usage and audit."""

from __future__ import annotations

import hashlib
import json
import re
import shutil
import sqlite3
import threading
from contextlib import contextmanager
from datetime import date, datetime, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any, Iterable, Iterator

from .config import estimate_tokens
from .money import CENT, money

SCHEMA_VERSION = 2
MEMORY_CATEGORIES = {
    "preference", "fact", "goal", "habit", "decision", "lesson", "note", "summary",
}
ACCOUNT_TYPES = {"cash", "bank", "savings", "wallet", "credit", "other"}
TXN_TYPES = {"expense", "income", "transfer", "refund", "adjustment"}

DEFAULT_EXPENSE = [
    "Food", "Groceries", "Transport", "Education", "Technology", "Shopping",
    "Health", "Entertainment", "Bills", "Subscriptions", "Family", "Business",
    "Charity", "Travel", "Other",
]
DEFAULT_INCOME = ["Salary", "Freelance", "Software", "Business", "Gifts", "Refunds", "Other"]


def utcnow() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


def _norm(text: str) -> str:
    return re.sub(r"\s+", " ", (text or "").strip().lower())


def _dedupe_key(category: str, project: str | None, content: str) -> str:
    raw = f"{category}|{_norm(project or '')}|{_norm(content)}"
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()


class Database:
    def __init__(self, path: Path | str):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._closed = False
        self.conn = sqlite3.connect(
            str(self.path), check_same_thread=False, isolation_level=None
        )
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.execute("PRAGMA foreign_keys=ON")
        self.conn.execute("PRAGMA synchronous=NORMAL")
        self.conn.execute("PRAGMA busy_timeout=5000")
        self._migrate()
        self._seed()

    # ---------------------------------------------------------------- infra
    @contextmanager
    def tx(self) -> Iterator[sqlite3.Connection]:
        with self._lock:
            self.conn.execute("BEGIN IMMEDIATE")
            try:
                yield self.conn
            except Exception:
                self.conn.rollback()
                raise
            else:
                self.conn.commit()

    def _migrate(self) -> None:
        with self._lock:
            version = self.conn.execute("PRAGMA user_version").fetchone()[0]
            if version > SCHEMA_VERSION:
                raise RuntimeError(
                    f"Database schema v{version} is newer than this app (v{SCHEMA_VERSION})."
                )
            if version == SCHEMA_VERSION:
                return
            if version > 0 and self.path.exists() and self.path.stat().st_size > 0:
                backup_dir = self.path.parent / "backups"
                backup_dir.mkdir(parents=True, exist_ok=True)
                stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
                shutil.copy2(self.path, backup_dir / f"{self.path.stem}-pre-v{SCHEMA_VERSION}-{stamp}.db")
            self.conn.executescript(SCHEMA)
            self.conn.execute(f"PRAGMA user_version={SCHEMA_VERSION}")

    def _seed(self) -> None:
        core = {
            "assistant.name": "Finora",
            "assistant.role": "Private financial intelligence assistant.",
            "user.currency": "INR",
            "user.timezone": "Asia/Kolkata",
            "financial.rule": (
                "The database is the source of truth. Never fabricate balances, "
                "transactions, amounts or dates."
            ),
            "tone": (
                "Calm, precise, conversational, financially organised. Concise by "
                "default, natural emojis, no asterisk markdown."
            ),
        }
        active = {
            "current_focus": "No active financial task.",
            "pending_actions": "None recorded.",
        }
        with self.tx() as conn:
            for key, value in core.items():
                conn.execute(
                    "INSERT OR IGNORE INTO core_memory(key, value, updated_at) VALUES(?,?,?)",
                    (key, value, utcnow()),
                )
            for key, value in active.items():
                conn.execute(
                    "INSERT OR IGNORE INTO active_state(key, value, updated_at) VALUES(?,?,?)",
                    (key, value, utcnow()),
                )
            conn.execute(
                "INSERT OR IGNORE INTO accounts(name, type, currency, initial_balance, "
                "created_at, active) VALUES(?,?,?,?,?,1)",
                ("Cash", "cash", "INR", "0.00", utcnow()),
            )
            for kind, names in (("expense", DEFAULT_EXPENSE), ("income", DEFAULT_INCOME)):
                for name in names:
                    conn.execute(
                        "INSERT OR IGNORE INTO categories(name, kind, active) VALUES(?,?,1)",
                        (name, kind),
                    )

    def close(self) -> None:
        with self._lock:
            if self._closed:
                return
            self._closed = True
            self.conn.close()

    def backup_to(self, dest: Path) -> None:
        with self._lock:
            dest.parent.mkdir(parents=True, exist_ok=True)
            target = sqlite3.connect(str(dest))
            try:
                self.conn.backup(target)
            finally:
                target.close()

    # ---------------------------------------------------------- conversations
    def ensure_conversation(self, chat_id: int) -> sqlite3.Row:
        with self.tx() as conn:
            row = conn.execute(
                "SELECT * FROM conversations WHERE chat_id=? AND active=1", (chat_id,)
            ).fetchone()
            if row:
                return row
            conn.execute(
                "INSERT INTO conversations(chat_id, started_at, active) VALUES(?,?,1)",
                (chat_id, utcnow()),
            )
            return conn.execute(
                "SELECT * FROM conversations WHERE chat_id=? AND active=1", (chat_id,)
            ).fetchone()

    def reset_conversation(self, chat_id: int) -> sqlite3.Row:
        with self.tx() as conn:
            conn.execute(
                "UPDATE conversations SET active=0, reset_at=? WHERE chat_id=? AND active=1",
                (utcnow(), chat_id),
            )
            conn.execute(
                "INSERT INTO conversations(chat_id, started_at, active) VALUES(?,?,1)",
                (chat_id, utcnow()),
            )
            return conn.execute(
                "SELECT * FROM conversations WHERE chat_id=? AND active=1", (chat_id,)
            ).fetchone()

    # --------------------------------------------------------------- messages
    def add_message(self, conversation_id: int, chat_id: int, role: str, content: str) -> int:
        role = role if role in ("user", "assistant") else "user"
        with self.tx() as conn:
            cur = conn.execute(
                "INSERT INTO messages(conversation_id, chat_id, role, content, created_at, est_tokens) "
                "VALUES(?,?,?,?,?,?)",
                (conversation_id, chat_id, role, content, utcnow(), estimate_tokens(content)),
            )
            return int(cur.lastrowid)

    def get_recent_messages(self, conversation_id: int, limit: int = 30,
                            before_id: int | None = None) -> list[sqlite3.Row]:
        with self._lock:
            if before_id is None:
                rows = self.conn.execute(
                    "SELECT * FROM messages WHERE conversation_id=? ORDER BY id DESC LIMIT ?",
                    (conversation_id, limit),
                ).fetchall()
            else:
                rows = self.conn.execute(
                    "SELECT * FROM messages WHERE conversation_id=? AND id<? "
                    "ORDER BY id DESC LIMIT ?",
                    (conversation_id, before_id, limit),
                ).fetchall()
        return list(reversed(rows))

    def get_uncompacted_messages(self, conversation_id: int,
                                 compacted_through_id: int) -> list[sqlite3.Row]:
        with self._lock:
            return self.conn.execute(
                "SELECT * FROM messages WHERE conversation_id=? AND id>? ORDER BY id",
                (conversation_id, compacted_through_id),
            ).fetchall()

    def message_count(self, conversation_id: int | None = None) -> int:
        with self._lock:
            if conversation_id is None:
                row = self.conn.execute("SELECT COUNT(*) AS n FROM messages").fetchone()
            else:
                row = self.conn.execute(
                    "SELECT COUNT(*) AS n FROM messages WHERE conversation_id=?",
                    (conversation_id,),
                ).fetchone()
        return int(row["n"])

    # ---------------------------------------------------------- memory layers
    def get_core_memory(self) -> dict[str, str]:
        with self._lock:
            rows = self.conn.execute("SELECT key, value FROM core_memory ORDER BY key").fetchall()
        return {r["key"]: r["value"] for r in rows}

    def set_core_memory(self, key: str, value: str) -> None:
        with self.tx() as conn:
            conn.execute(
                "INSERT INTO core_memory(key, value, updated_at) VALUES(?,?,?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at",
                (key.strip()[:80], value.strip()[:1200], utcnow()),
            )

    def get_active_state(self) -> dict[str, str]:
        with self._lock:
            rows = self.conn.execute("SELECT key, value FROM active_state ORDER BY key").fetchall()
        return {r["key"]: r["value"] for r in rows}

    def set_active_state(self, key: str, value: str) -> None:
        with self.tx() as conn:
            conn.execute(
                "INSERT INTO active_state(key, value, updated_at) VALUES(?,?,?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at",
                (key.strip()[:80], value.strip()[:1200], utcnow()),
            )

    def _replace_active_state(self, conn: sqlite3.Connection, state: dict[str, str]) -> None:
        if not state:
            return
        conn.execute("DELETE FROM active_state")
        now = utcnow()
        for key, value in list(state.items())[:20]:
            key, value = str(key).strip()[:80], str(value).strip()[:1200]
            if key and value:
                conn.execute(
                    "INSERT INTO active_state(key, value, updated_at) VALUES(?,?,?)",
                    (key, value, now),
                )

    def _add_memory(self, conn: sqlite3.Connection, category: str, content: str,
                    project: str | None = None, importance: float = 0.5,
                    confidence: float = 0.7, source: str = "manual",
                    source_message_id: int | None = None) -> bool:
        category = category if category in MEMORY_CATEGORIES else "note"
        content = (content or "").strip()
        if len(content) < 3:
            return False
        key = _dedupe_key(category, project, content)
        cur = conn.execute(
            "INSERT OR IGNORE INTO memories(category, project, content, importance, confidence, "
            "source, source_message_id, dedupe_key, created_at, updated_at, archived) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,0)",
            (
                category, (project or "").strip()[:120] or None, content[:4000],
                max(0.0, min(1.0, float(importance))),
                max(0.0, min(1.0, float(confidence))),
                source[:40], source_message_id, key, utcnow(), utcnow(),
            ),
        )
        return cur.rowcount > 0

    def add_memory(self, category: str, content: str, project: str | None = None,
                   importance: float = 0.5, confidence: float = 0.7,
                   source: str = "manual", source_message_id: int | None = None) -> bool:
        with self.tx() as conn:
            return self._add_memory(
                conn, category, content, project, importance, confidence,
                source, source_message_id,
            )

    def search_memories(self, query: str, limit: int = 20,
                        project: str | None = None) -> list[dict[str, Any]]:
        if not query.strip():
            return []
        sql = (
            "SELECT m.*, bm25(memories_fts) AS rank FROM memories_fts "
            "JOIN memories m ON m.id = memories_fts.rowid "
            "WHERE memories_fts MATCH ? AND m.archived=0"
        )
        params: list[Any] = [query]
        if project:
            sql += " AND m.project = ? COLLATE NOCASE"
            params.append(project)
        sql += " ORDER BY rank LIMIT ?"
        params.append(max(1, limit))
        try:
            with self._lock:
                rows = self.conn.execute(sql, params).fetchall()
        except sqlite3.OperationalError:
            return []
        return [dict(r) for r in rows]

    def get_recent_memories(self, limit: int = 10) -> list[dict[str, Any]]:
        with self._lock:
            rows = self.conn.execute(
                "SELECT * FROM memories WHERE archived=0 ORDER BY created_at DESC LIMIT ?",
                (limit,),
            ).fetchall()
        return [dict(r) for r in rows]

    def search_archive(self, query: str, limit: int = 8,
                       exclude_ids: Iterable[int] = ()) -> list[dict[str, Any]]:
        if not query.strip():
            return []
        excluded = set(exclude_ids)
        try:
            with self._lock:
                rows = self.conn.execute(
                    "SELECT msg.id, msg.role, msg.content, msg.created_at, "
                    "bm25(messages_fts) AS rank FROM messages_fts "
                    "JOIN messages msg ON msg.id = messages_fts.rowid "
                    "WHERE messages_fts MATCH ? ORDER BY rank LIMIT ?",
                    (query, max(limit * 3, limit)),
                ).fetchall()
        except sqlite3.OperationalError:
            return []
        out = []
        for row in rows:
            if row["id"] in excluded:
                continue
            out.append(dict(row))
            if len(out) >= limit:
                break
        return out

    def memory_counts(self) -> dict[str, int]:
        with self._lock:
            rows = self.conn.execute(
                "SELECT category, COUNT(*) AS n FROM memories WHERE archived=0 GROUP BY category"
            ).fetchall()
        return {r["category"]: int(r["n"]) for r in rows}

    # ------------------------------------------------------------- accounts
    def get_accounts(self, active_only: bool = True) -> list[dict[str, Any]]:
        sql = "SELECT * FROM accounts"
        if active_only:
            sql += " WHERE active=1"
        sql += " ORDER BY CASE type WHEN 'cash' THEN 0 ELSE 1 END, name"
        with self._lock:
            return [dict(r) for r in self.conn.execute(sql).fetchall()]

    def get_account(self, name_or_id: str | int | None) -> dict[str, Any] | None:
        if name_or_id is None or name_or_id == "":
            return None
        with self._lock:
            if isinstance(name_or_id, int) or str(name_or_id).isdigit():
                row = self.conn.execute(
                    "SELECT * FROM accounts WHERE id=?", (int(name_or_id),)
                ).fetchone()
            else:
                row = self.conn.execute(
                    "SELECT * FROM accounts WHERE name=? COLLATE NOCASE", (str(name_or_id),)
                ).fetchone()
        return dict(row) if row else None

    def resolve_account(self, name: str | None, fallback: str = "Cash") -> dict[str, Any]:
        account = self.get_account(name) if name else None
        if account:
            return account
        accounts = self.get_accounts()
        if name:
            needle = str(name).strip().lower()
            matches = [
                acc for acc in accounts
                if needle and (needle in acc["name"].lower() or acc["name"].lower() in needle)
            ]
            if len(matches) == 1:
                return matches[0]
        if not accounts:
            account_id = self.create_account(fallback, "cash")
            return self.get_account(account_id)  # type: ignore[return-value]
        for acc in accounts:
            if acc["name"].lower() == fallback.lower():
                return acc
        return accounts[0]

    def create_account(self, name: str, kind: str = "cash", currency: str = "INR",
                       initial_balance: Decimal | str = "0") -> int:
        name = (name or "").strip()[:80]
        if not name:
            raise ValueError("Account name is required.")
        kind = kind if kind in ACCOUNT_TYPES else "other"
        try:
            with self.tx() as conn:
                cur = conn.execute(
                    "INSERT INTO accounts(name, type, currency, initial_balance, created_at, active) "
                    "VALUES(?,?,?,?,?,1)",
                    (name, kind, currency.upper()[:8], str(money(initial_balance)), utcnow()),
                )
                return int(cur.lastrowid)
        except sqlite3.IntegrityError as exc:
            raise ValueError(f"An account named {name} already exists.") from exc

    def update_account(self, account_id: int, **changes: Any) -> bool:
        allowed = {"name", "type", "currency", "initial_balance", "active"}
        clean = {k: v for k, v in changes.items() if k in allowed}
        if not clean:
            return False
        if "initial_balance" in clean:
            clean["initial_balance"] = str(money(clean["initial_balance"]))
        sets = ", ".join(f"{key}=?" for key in clean)
        with self.tx() as conn:
            cur = conn.execute(f"UPDATE accounts SET {sets} WHERE id=?",
                               [*clean.values(), account_id])
            return cur.rowcount > 0

    def account_balance(self, account_id: int) -> Decimal:
        with self._lock:
            row = self.conn.execute(
                "SELECT initial_balance AS init FROM accounts WHERE id=?", (account_id,)
            ).fetchone()
            if not row:
                return Decimal("0.00")
            totals = self.conn.execute(
                "SELECT "
                "COALESCE(SUM(CASE WHEN type='income' THEN CAST(amount AS REAL) ELSE 0 END),0) AS income, "
                "COALESCE(SUM(CASE WHEN type='expense' THEN CAST(amount AS REAL) ELSE 0 END),0) AS expense, "
                "COALESCE(SUM(CASE WHEN type='refund' THEN CAST(amount AS REAL) ELSE 0 END),0) AS refund, "
                "COALESCE(SUM(CASE WHEN type='adjustment' THEN CAST(amount AS REAL) ELSE 0 END),0) AS adjustment, "
                "COALESCE(SUM(CASE WHEN type='transfer' AND to_account_id=? THEN CAST(amount AS REAL) ELSE 0 END),0) AS transfer_in, "
                "COALESCE(SUM(CASE WHEN type='transfer' AND account_id=? THEN CAST(amount AS REAL) ELSE 0 END),0) AS transfer_out "
                "FROM transactions WHERE account_id=? OR (type='transfer' AND to_account_id=?)",
                (account_id, account_id, account_id, account_id),
            ).fetchone()
        balance = (
            Decimal(str(row["init"])) + Decimal(str(totals["income"]))
            - Decimal(str(totals["expense"])) + Decimal(str(totals["refund"]))
            + Decimal(str(totals["adjustment"])) + Decimal(str(totals["transfer_in"]))
            - Decimal(str(totals["transfer_out"]))
        )
        return money(balance)

    def balances(self) -> list[dict[str, Any]]:
        out = []
        for account in self.get_accounts():
            item = dict(account)
            item["balance"] = self.account_balance(int(account["id"]))
            out.append(item)
        return out

    def total_balance(self) -> Decimal:
        return money(sum((a["balance"] for a in self.balances()), Decimal("0")))

    def reconcile_account(self, account_id: int, actual_balance: Decimal, note: str) -> int | None:
        current = self.account_balance(account_id)
        delta = money(actual_balance) - current
        if delta == 0:
            return None
        return self.add_transaction(
            "adjustment", abs(delta), "Balance reconciliation",
            account_id=account_id, notes=note or "Manual reconciliation",
            occurred_on=date.today(), signed_amount=delta,
        )

    # ------------------------------------------------------------ categories
    def get_categories(self, kind: str | None = None) -> list[dict[str, Any]]:
        with self._lock:
            if kind:
                rows = self.conn.execute(
                    "SELECT * FROM categories WHERE active=1 AND kind=? ORDER BY name", (kind,)
                ).fetchall()
            else:
                rows = self.conn.execute(
                    "SELECT * FROM categories WHERE active=1 ORDER BY kind, name"
                ).fetchall()
        return [dict(r) for r in rows]

    def get_category(self, name: str | None) -> dict[str, Any] | None:
        if not name:
            return None
        with self._lock:
            row = self.conn.execute(
                "SELECT * FROM categories WHERE name=? COLLATE NOCASE AND active=1", (name,)
            ).fetchone()
        return dict(row) if row else None

    def create_category(self, name: str, kind: str = "expense") -> int:
        name = (name or "").strip()[:60]
        if not name:
            raise ValueError("Category name is required.")
        kind = kind if kind in ("expense", "income") else "expense"
        with self.tx() as conn:
            conn.execute(
                "INSERT OR IGNORE INTO categories(name, kind, active) VALUES(?,?,1)",
                (name, kind),
            )
            row = conn.execute(
                "SELECT id FROM categories WHERE name=? COLLATE NOCASE", (name,)
            ).fetchone()
        return int(row["id"])

    # ---------------------------------------------------------- transactions
    def add_transaction(self, txn_type: str, amount: Decimal | str, description: str,
                        account_id: int, category_id: int | None = None,
                        occurred_on: date | str | None = None,
                        occurred_time: str | None = None,
                        to_account_id: int | None = None, merchant: str | None = None,
                        notes: str | None = None, refund_of_id: int | None = None,
                        status: str = "recorded", signed_amount: Decimal | None = None,
                        ) -> int:
        txn_type = txn_type if txn_type in TXN_TYPES else "expense"
        if txn_type == "transfer" and not to_account_id:
            raise ValueError("A transfer needs a destination account.")
        if txn_type == "transfer" and to_account_id == account_id:
            raise ValueError("Choose two different accounts for a transfer.")
        if signed_amount is not None:
            amount_value = money(signed_amount)
        else:
            amount_value = money(amount)
            if amount_value <= 0:
                raise ValueError("Amount must be greater than zero.")
        if txn_type != "adjustment" and amount_value <= 0:
            raise ValueError("Amount must be greater than zero.")
        when = occurred_on or date.today()
        when_text = when.isoformat() if isinstance(when, date) else str(when)
        clock = occurred_time or datetime.now().strftime("%H:%M")
        occurred_at = f"{when_text} {clock}:00"
        account = self.get_account(account_id)
        if not account:
            raise ValueError("Unknown account.")
        with self.tx() as conn:
            cur = conn.execute(
                "INSERT INTO transactions(type, amount, currency, description, category_id, "
                "account_id, to_account_id, occurred_at, merchant, notes, refund_of_id, status, "
                "created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    txn_type, str(amount_value), account["currency"], description.strip()[:400],
                    category_id, account_id, to_account_id, occurred_at,
                    (merchant or "").strip()[:120] or None, (notes or "").strip()[:1000] or None,
                    refund_of_id, status if status in ("recorded", "needs_review") else "recorded",
                    utcnow(),
                ),
            )
            txn_id = int(cur.lastrowid)
            self._audit(conn, txn_id, "created", None, self._txn_dict(conn, txn_id))
        return txn_id

    @staticmethod
    def _txn_dict(conn: sqlite3.Connection, txn_id: int) -> dict[str, Any] | None:
        row = conn.execute("SELECT * FROM transactions WHERE id=?", (txn_id,)).fetchone()
        return dict(row) if row else None

    def _audit(self, conn: sqlite3.Connection, txn_id: int, action: str,
               before: dict[str, Any] | None, after: dict[str, Any] | None) -> None:
        conn.execute(
            "INSERT INTO transaction_audit(transaction_id, action, before_json, after_json, created_at) "
            "VALUES(?,?,?,?,?)",
            (txn_id, action, json.dumps(before, default=str) if before else None,
             json.dumps(after, default=str) if after else None, utcnow()),
        )

    def get_transaction(self, txn_id: int) -> dict[str, Any] | None:
        with self._lock:
            row = self.conn.execute(
                "SELECT t.*, c.name AS category, a.name AS account, ta.name AS to_account "
                "FROM transactions t LEFT JOIN categories c ON c.id=t.category_id "
                "LEFT JOIN accounts a ON a.id=t.account_id "
                "LEFT JOIN accounts ta ON ta.id=t.to_account_id WHERE t.id=?",
                (txn_id,),
            ).fetchone()
        return dict(row) if row else None

    def update_transaction(self, txn_id: int, changes: dict[str, Any]) -> bool:
        allowed = {"amount", "description", "category_id", "account_id", "to_account_id",
                   "occurred_at", "merchant", "notes", "status", "type"}
        clean = {k: v for k, v in changes.items() if k in allowed}
        if not clean:
            return False
        with self.tx() as conn:
            before = self._txn_dict(conn, txn_id)
            if not before:
                return False
            sets = ", ".join(f"{key}=?" for key in clean)
            conn.execute(f"UPDATE transactions SET {sets} WHERE id=?",
                         [*clean.values(), txn_id])
            after = self._txn_dict(conn, txn_id)
            self._audit(conn, txn_id, "updated", before, after)
        return True

    def delete_transaction(self, txn_id: int, reason: str = "user deletion") -> bool:
        with self.tx() as conn:
            before = self._txn_dict(conn, txn_id)
            if not before:
                return False
            self._audit(conn, txn_id, f"deleted: {reason[:100]}", before, None)
            cur = conn.execute("DELETE FROM transactions WHERE id=?", (txn_id,))
            return cur.rowcount > 0

    def last_transaction(self) -> dict[str, Any] | None:
        with self._lock:
            row = self.conn.execute(
                "SELECT t.*, c.name AS category, a.name AS account "
                "FROM transactions t LEFT JOIN categories c ON c.id=t.category_id "
                "LEFT JOIN accounts a ON a.id=t.account_id ORDER BY t.id DESC LIMIT 1"
            ).fetchone()
        return dict(row) if row else None

    def find_duplicate(self, txn_type: str, amount: Decimal, account_id: int,
                       description: str, occurred_on: str) -> dict[str, Any] | None:
        with self._lock:
            row = self.conn.execute(
                "SELECT * FROM transactions WHERE type=? AND amount=? AND account_id=? "
                "AND date(occurred_at)=? AND lower(description)=? "
                "ORDER BY id DESC LIMIT 1",
                (txn_type, str(money(amount)), account_id, occurred_on,
                 (description or "").strip().lower()),
            ).fetchone()
        return dict(row) if row else None

    def list_transactions(self, start: date | str | None = None, end: date | str | None = None,
                          txn_type: str | None = None, account_id: int | None = None,
                          category_id: int | None = None, search: str | None = None,
                          limit: int = 100, offset: int = 0) -> list[dict[str, Any]]:
        sql = (
            "SELECT t.*, c.name AS category, a.name AS account, ta.name AS to_account "
            "FROM transactions t LEFT JOIN categories c ON c.id=t.category_id "
            "LEFT JOIN accounts a ON a.id=t.account_id "
            "LEFT JOIN accounts ta ON ta.id=t.to_account_id WHERE 1=1"
        )
        params: list[Any] = []
        if start:
            sql += " AND date(t.occurred_at)>=?"
            params.append(str(start))
        if end:
            sql += " AND date(t.occurred_at)<=?"
            params.append(str(end))
        if txn_type:
            sql += " AND t.type=?"
            params.append(txn_type)
        if account_id:
            sql += " AND (t.account_id=? OR t.to_account_id=?)"
            params += [account_id, account_id]
        if category_id:
            sql += " AND t.category_id=?"
            params.append(category_id)
        if search:
            sql += " AND (lower(t.description) LIKE ? OR lower(COALESCE(t.notes,'')) LIKE ?)"
            params += [f"%{search.lower()}%", f"%{search.lower()}%"]
        sql += " ORDER BY t.occurred_at DESC, t.id DESC LIMIT ? OFFSET ?"
        params += [max(1, limit), max(0, offset)]
        with self._lock:
            return [dict(r) for r in self.conn.execute(sql, params).fetchall()]

    def range_transactions(self, start: date | str, end: date | str) -> list[dict[str, Any]]:
        return self.list_transactions(start, end, limit=10000)

    # --------------------------------------------------------------- budgets
    def set_budget(self, category_id: int, month: str, amount: Decimal | str) -> None:
        amount_value = money(amount)
        if amount_value <= 0:
            raise ValueError("Budget amount must be greater than zero.")
        with self.tx() as conn:
            conn.execute(
                "INSERT INTO budgets(category_id, month, amount, created_at) VALUES(?,?,?,?) "
                "ON CONFLICT(category_id, month) DO UPDATE SET amount=excluded.amount",
                (category_id, month, str(amount_value), utcnow()),
            )

    def get_budgets(self, month: str) -> list[dict[str, Any]]:
        with self._lock:
            rows = self.conn.execute(
                "SELECT b.*, c.name AS category FROM budgets b "
                "JOIN categories c ON c.id=b.category_id WHERE b.month=? ORDER BY c.name",
                (month,),
            ).fetchall()
        return [dict(r) for r in rows]

    def delete_budget(self, category_id: int, month: str) -> bool:
        with self.tx() as conn:
            cur = conn.execute(
                "DELETE FROM budgets WHERE category_id=? AND month=?", (category_id, month)
            )
            return cur.rowcount > 0

    # ---------------------------------------------------------- savings goals
    def add_goal(self, name: str, target: Decimal | str, target_date: str | None = None,
                 notes: str | None = None, saved: Decimal | str = "0") -> int:
        name = (name or "").strip()[:120]
        if not name:
            raise ValueError("Goal name is required.")
        target_value = money(target)
        if target_value <= 0:
            raise ValueError("Goal target must be greater than zero.")
        with self.tx() as conn:
            cur = conn.execute(
                "INSERT INTO savings_goals(name, target_amount, saved_amount, target_date, "
                "status, notes, created_at, updated_at) VALUES(?,?,?,?, 'active', ?,?,?)",
                (name, str(target_value), str(money(saved)),
                 target_date, (notes or "")[:500] or None, utcnow(), utcnow()),
            )
            return int(cur.lastrowid)

    def get_goals(self, include_done: bool = False) -> list[dict[str, Any]]:
        sql = "SELECT * FROM savings_goals"
        if not include_done:
            sql += " WHERE status='active'"
        sql += " ORDER BY CASE status WHEN 'active' THEN 0 ELSE 1 END, created_at DESC"
        with self._lock:
            return [dict(r) for r in self.conn.execute(sql).fetchall()]

    def contribute_goal(self, goal_id: int, amount: Decimal | str) -> dict[str, Any] | None:
        amount_value = money(amount)
        with self.tx() as conn:
            row = conn.execute("SELECT * FROM savings_goals WHERE id=?", (goal_id,)).fetchone()
            if not row:
                return None
            total = money(Decimal(str(row["saved_amount"])) + amount_value)
            target = Decimal(str(row["target_amount"]))
            status = "done" if total >= target else "active"
            conn.execute(
                "UPDATE savings_goals SET saved_amount=?, status=?, updated_at=? WHERE id=?",
                (str(total), status, utcnow(), goal_id),
            )
            return dict(conn.execute("SELECT * FROM savings_goals WHERE id=?", (goal_id,)).fetchone())

    def set_goal_saved(self, goal_id: int, amount: Decimal | str) -> bool:
        with self.tx() as conn:
            row = conn.execute("SELECT target_amount FROM savings_goals WHERE id=?", (goal_id,)).fetchone()
            if not row:
                return False
            total = money(amount)
            status = "done" if total >= Decimal(str(row["target_amount"])) else "active"
            conn.execute(
                "UPDATE savings_goals SET saved_amount=?, status=?, updated_at=? WHERE id=?",
                (str(total), status, utcnow(), goal_id),
            )
            return True

    def delete_goal(self, goal_id: int) -> bool:
        with self.tx() as conn:
            cur = conn.execute("DELETE FROM savings_goals WHERE id=?", (goal_id,))
            return cur.rowcount > 0

    # ------------------------------------------------------- pending actions
    def set_pending(self, chat_id: int, kind: str, payload: dict[str, Any], question: str) -> None:
        with self.tx() as conn:
            conn.execute("DELETE FROM pending_actions WHERE chat_id=?", (chat_id,))
            conn.execute(
                "INSERT INTO pending_actions(chat_id, kind, payload, question, created_at) "
                "VALUES(?,?,?,?,?)",
                (chat_id, kind[:40], json.dumps(payload, default=str), question[:1000], utcnow()),
            )

    def get_pending(self, chat_id: int) -> dict[str, Any] | None:
        with self._lock:
            row = self.conn.execute(
                "SELECT * FROM pending_actions WHERE chat_id=? ORDER BY id DESC LIMIT 1",
                (chat_id,),
            ).fetchone()
        if not row:
            return None
        item = dict(row)
        try:
            item["payload"] = json.loads(item["payload"])
        except Exception:
            item["payload"] = {}
        return item

    def clear_pending(self, chat_id: int) -> None:
        with self.tx() as conn:
            conn.execute("DELETE FROM pending_actions WHERE chat_id=?", (chat_id,))

    # ------------------------------------------------------------ scheduler
    def report_already_sent(self, kind: str, period_start: str, period_end: str) -> bool:
        with self._lock:
            row = self.conn.execute(
                "SELECT 1 FROM report_runs WHERE kind=? AND period_start=? AND period_end=?",
                (kind, period_start, period_end),
            ).fetchone()
        return row is not None

    def record_report_run(self, kind: str, period_start: str, period_end: str,
                          chat_id: int | None = None,
                          meta: str | dict | None = None) -> bool:
        if isinstance(meta, dict):
            meta = json.dumps(meta, ensure_ascii=False)
        try:
            with self.tx() as conn:
                conn.execute(
                    "INSERT INTO report_runs(kind, period_start, period_end, chat_id, created_at, meta) "
                    "VALUES(?,?,?,?,?,?)",
                    (kind, period_start, period_end, chat_id, utcnow(), meta),
                )
            return True
        except sqlite3.IntegrityError:
            return False

    def delete_report_run(self, kind: str, period_start: str, period_end: str) -> None:
        with self.tx() as conn:
            conn.execute(
                "DELETE FROM report_runs WHERE kind=? AND period_start=? AND period_end=?",
                (kind, period_start, period_end),
            )

    def get_setting(self, key: str, default: str | None = None) -> str | None:
        with self._lock:
            row = self.conn.execute(
                "SELECT value FROM settings WHERE key=?", (key,)
            ).fetchone()
        return row["value"] if row else default

    def set_setting(self, key: str, value: str) -> None:
        with self.tx() as conn:
            conn.execute(
                "INSERT INTO settings(key, value) VALUES(?,?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (key, value),
            )

    # ---------------------------------------------------------- file records
    def record_file(self, kind: str, path: str, chat_id: int | None = None) -> int:
        with self.tx() as conn:
            cur = conn.execute(
                "INSERT INTO file_generations(kind, path, chat_id, created_at) VALUES(?,?,?,?)",
                (kind[:40], path[:500], chat_id, utcnow()),
            )
            return int(cur.lastrowid)

    def recent_files(self, limit: int = 5) -> list[dict[str, Any]]:
        with self._lock:
            rows = self.conn.execute(
                "SELECT * FROM file_generations ORDER BY id DESC LIMIT ?", (limit,)
            ).fetchall()
        return [dict(r) for r in rows]

    # ----------------------------------------------------------------- usage
    def usage_add(self, model: str, request_type: str, conversation_id: int | None,
                  input_tokens: int | None, output_tokens: int | None,
                  cached_tokens: int | None, cache_miss_tokens: int | None,
                  reasoning_tokens: int | None, total_tokens: int | None,
                  est_input_tokens: int | None, est_output_tokens: int | None,
                  cost_estimate: float | None, error: str | None = None) -> None:
        with self.tx() as conn:
            conn.execute(
                "INSERT INTO usage(ts, model, request_type, conversation_id, input_tokens, "
                "output_tokens, cached_tokens, cache_miss_tokens, reasoning_tokens, total_tokens, "
                "est_input_tokens, est_output_tokens, cost_estimate, error) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    utcnow(), model[:80], request_type[:40], conversation_id, input_tokens,
                    output_tokens, cached_tokens, cache_miss_tokens, reasoning_tokens,
                    total_tokens, est_input_tokens, est_output_tokens, cost_estimate, error,
                ),
            )

    def usage_summary(self, period: str = "all") -> dict[str, Any]:
        where = {
            "today": "date(ts)=date('now')",
            "week": "ts >= datetime('now','-7 days')",
            "month": "strftime('%Y-%m', ts)=strftime('%Y-%m','now')",
            "all": "1=1",
        }.get(period, "1=1")
        with self._lock:
            row = self.conn.execute(
                "SELECT COUNT(*) AS requests, "
                "COALESCE(SUM(CASE WHEN error IS NULL THEN 1 ELSE 0 END),0) AS ok_requests, "
                "COALESCE(SUM(input_tokens),0) AS input_tokens, "
                "COALESCE(SUM(output_tokens),0) AS output_tokens, "
                "COALESCE(SUM(cached_tokens),0) AS cached_tokens, "
                "COALESCE(SUM(cache_miss_tokens),0) AS cache_miss_tokens, "
                "COALESCE(SUM(reasoning_tokens),0) AS reasoning_tokens, "
                "COALESCE(SUM(total_tokens),0) AS total_tokens, "
                "COALESCE(SUM(CASE WHEN error IS NULL AND cost_estimate IS NOT NULL "
                "THEN 1 ELSE 0 END),0) AS priced, "
                "COALESCE(SUM(CASE WHEN error IS NULL AND cost_estimate IS NULL "
                "THEN 1 ELSE 0 END),0) AS unpriced, "
                "COALESCE(SUM(CASE WHEN error IS NOT NULL THEN 1 ELSE 0 END),0) AS errors, "
                "COALESCE(SUM(cost_estimate),0) AS cost "
                f"FROM usage WHERE {where}"
            ).fetchone()
        return dict(row)

    def usage_recent(self, limit: int = 5) -> list[dict[str, Any]]:
        with self._lock:
            rows = self.conn.execute(
                "SELECT * FROM usage ORDER BY id DESC LIMIT ?", (limit,)
            ).fetchall()
        return [dict(r) for r in rows]

    # ------------------------------------------------------------ compaction
    def record_compaction_failure(self, conversation_id: int, from_id: int, to_id: int,
                                  error: str) -> None:
        with self.tx() as conn:
            conn.execute(
                "INSERT INTO compactions(conversation_id, from_message_id, to_message_id, "
                "summary, memories_added, status, error, created_at) "
                "VALUES(?,?,?,?,0,'failed',?,?)",
                (conversation_id, from_id, to_id, "", (error or "")[:1000], utcnow()),
            )

    def apply_compaction(self, conversation_id: int, through_id: int, summary: str,
                         active_state: dict[str, str], memories: list[dict[str, Any]],
                         from_message_id: int) -> dict[str, int]:
        added = {"memories": 0}
        with self.tx() as conn:
            self._replace_active_state(conn, active_state)
            for mem in memories[:12]:
                if self._add_memory(
                    conn,
                    str(mem.get("category", "note")),
                    str(mem.get("content", "")),
                    None,
                    float(mem.get("importance", 0.6) or 0.6),
                    float(mem.get("confidence", 0.7) or 0.7),
                    "compaction",
                ):
                    added["memories"] += 1
            conn.execute(
                "INSERT INTO compactions(conversation_id, from_message_id, to_message_id, "
                "summary, memories_added, status, error, created_at) "
                "VALUES(?,?,?,?,?,'ok',NULL,?)",
                (conversation_id, from_message_id, through_id, summary[:8000],
                 added["memories"], utcnow()),
            )
            conn.execute(
                "UPDATE conversations SET compacted_through_id=? WHERE id=?",
                (through_id, conversation_id),
            )
            self._add_memory(conn, "summary", summary, None, 0.6, 0.8, "compaction_summary")
        return added

    def last_compaction(self, conversation_id: int | None = None) -> dict[str, Any] | None:
        with self._lock:
            if conversation_id is None:
                row = self.conn.execute(
                    "SELECT * FROM compactions ORDER BY id DESC LIMIT 1"
                ).fetchone()
            else:
                row = self.conn.execute(
                    "SELECT * FROM compactions WHERE conversation_id=? ORDER BY id DESC LIMIT 1",
                    (conversation_id,),
                ).fetchone()
        return dict(row) if row else None


SCHEMA = """
CREATE TABLE IF NOT EXISTS conversations(
    id INTEGER PRIMARY KEY,
    chat_id INTEGER NOT NULL,
    started_at TEXT NOT NULL,
    reset_at TEXT,
    active INTEGER NOT NULL DEFAULT 1,
    compacted_through_id INTEGER NOT NULL DEFAULT 0
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_conversations_active
    ON conversations(chat_id) WHERE active=1;

CREATE TABLE IF NOT EXISTS messages(
    id INTEGER PRIMARY KEY,
    conversation_id INTEGER NOT NULL REFERENCES conversations(id),
    chat_id INTEGER NOT NULL,
    role TEXT NOT NULL,
    content TEXT NOT NULL,
    created_at TEXT NOT NULL,
    est_tokens INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_messages_conv ON messages(conversation_id, id);

CREATE VIRTUAL TABLE IF NOT EXISTS messages_fts USING fts5(
    content, content='messages', content_rowid='id'
);
CREATE TRIGGER IF NOT EXISTS messages_ai AFTER INSERT ON messages BEGIN
    INSERT INTO messages_fts(rowid, content) VALUES (new.id, new.content);
END;
CREATE TRIGGER IF NOT EXISTS messages_ad AFTER DELETE ON messages BEGIN
    INSERT INTO messages_fts(messages_fts, rowid, content) VALUES('delete', old.id, old.content);
END;
CREATE TRIGGER IF NOT EXISTS messages_au AFTER UPDATE ON messages BEGIN
    INSERT INTO messages_fts(messages_fts, rowid, content) VALUES('delete', old.id, old.content);
    INSERT INTO messages_fts(rowid, content) VALUES (new.id, new.content);
END;

CREATE TABLE IF NOT EXISTS memories(
    id INTEGER PRIMARY KEY,
    category TEXT NOT NULL,
    project TEXT,
    content TEXT NOT NULL,
    importance REAL NOT NULL DEFAULT 0.5,
    confidence REAL NOT NULL DEFAULT 0.7,
    source TEXT,
    source_message_id INTEGER,
    dedupe_key TEXT UNIQUE,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    archived INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_memories_cat ON memories(category, created_at);

CREATE VIRTUAL TABLE IF NOT EXISTS memories_fts USING fts5(
    content, content='memories', content_rowid='id'
);
CREATE TRIGGER IF NOT EXISTS memories_ai AFTER INSERT ON memories BEGIN
    INSERT INTO memories_fts(rowid, content) VALUES (new.id, new.content);
END;
CREATE TRIGGER IF NOT EXISTS memories_ad AFTER DELETE ON memories BEGIN
    INSERT INTO memories_fts(memories_fts, rowid, content) VALUES('delete', old.id, old.content);
END;
CREATE TRIGGER IF NOT EXISTS memories_au AFTER UPDATE ON memories BEGIN
    INSERT INTO memories_fts(memories_fts, rowid, content) VALUES('delete', old.id, old.content);
    INSERT INTO memories_fts(rowid, content) VALUES (new.id, new.content);
END;

CREATE TABLE IF NOT EXISTS core_memory(
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS active_state(
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS accounts(
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL UNIQUE COLLATE NOCASE,
    type TEXT NOT NULL DEFAULT 'cash',
    currency TEXT NOT NULL DEFAULT 'INR',
    initial_balance TEXT NOT NULL DEFAULT '0.00',
    created_at TEXT NOT NULL,
    active INTEGER NOT NULL DEFAULT 1
);

CREATE TABLE IF NOT EXISTS categories(
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL UNIQUE COLLATE NOCASE,
    kind TEXT NOT NULL DEFAULT 'expense',
    active INTEGER NOT NULL DEFAULT 1
);

CREATE TABLE IF NOT EXISTS transactions(
    id INTEGER PRIMARY KEY,
    type TEXT NOT NULL,
    amount TEXT NOT NULL,
    currency TEXT NOT NULL DEFAULT 'INR',
    description TEXT NOT NULL,
    category_id INTEGER REFERENCES categories(id),
    account_id INTEGER NOT NULL REFERENCES accounts(id),
    to_account_id INTEGER REFERENCES accounts(id),
    occurred_at TEXT NOT NULL,
    merchant TEXT,
    notes TEXT,
    refund_of_id INTEGER REFERENCES transactions(id),
    status TEXT NOT NULL DEFAULT 'recorded',
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_txn_date ON transactions(occurred_at);
CREATE INDEX IF NOT EXISTS idx_txn_account ON transactions(account_id);
CREATE INDEX IF NOT EXISTS idx_txn_type ON transactions(type);

CREATE TABLE IF NOT EXISTS transaction_audit(
    id INTEGER PRIMARY KEY,
    transaction_id INTEGER NOT NULL,
    action TEXT NOT NULL,
    before_json TEXT,
    after_json TEXT,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_audit_txn ON transaction_audit(transaction_id, id);

CREATE TABLE IF NOT EXISTS budgets(
    id INTEGER PRIMARY KEY,
    category_id INTEGER NOT NULL REFERENCES categories(id),
    month TEXT NOT NULL,
    amount TEXT NOT NULL,
    created_at TEXT NOT NULL,
    UNIQUE(category_id, month)
);

CREATE TABLE IF NOT EXISTS savings_goals(
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL,
    target_amount TEXT NOT NULL,
    saved_amount TEXT NOT NULL DEFAULT '0.00',
    target_date TEXT,
    status TEXT NOT NULL DEFAULT 'active',
    notes TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS pending_actions(
    id INTEGER PRIMARY KEY,
    chat_id INTEGER NOT NULL,
    kind TEXT NOT NULL,
    payload TEXT NOT NULL,
    question TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_pending_chat ON pending_actions(chat_id, id);

CREATE TABLE IF NOT EXISTS report_runs(
    id INTEGER PRIMARY KEY,
    kind TEXT NOT NULL,
    period_start TEXT NOT NULL,
    period_end TEXT NOT NULL,
    chat_id INTEGER,
    created_at TEXT NOT NULL,
    meta TEXT
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_report_run_unique
    ON report_runs(kind, period_start, period_end);

CREATE TABLE IF NOT EXISTS file_generations(
    id INTEGER PRIMARY KEY,
    kind TEXT NOT NULL,
    path TEXT NOT NULL,
    chat_id INTEGER,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS compactions(
    id INTEGER PRIMARY KEY,
    conversation_id INTEGER NOT NULL,
    from_message_id INTEGER,
    to_message_id INTEGER,
    summary TEXT NOT NULL DEFAULT '',
    memories_added INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'ok',
    error TEXT,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_compactions_conv ON compactions(conversation_id, id);

CREATE TABLE IF NOT EXISTS usage(
    id INTEGER PRIMARY KEY,
    ts TEXT NOT NULL,
    model TEXT,
    request_type TEXT,
    conversation_id INTEGER,
    input_tokens INTEGER,
    output_tokens INTEGER,
    cached_tokens INTEGER,
    cache_miss_tokens INTEGER,
    reasoning_tokens INTEGER,
    total_tokens INTEGER,
    est_input_tokens INTEGER,
    est_output_tokens INTEGER,
    cost_estimate REAL,
    error TEXT
);
CREATE INDEX IF NOT EXISTS idx_usage_ts ON usage(ts);

CREATE TABLE IF NOT EXISTS settings(
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
"""
