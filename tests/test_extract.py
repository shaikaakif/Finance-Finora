"""AI extraction is validated before it can touch financial records."""

from __future__ import annotations

import asyncio
from datetime import date

from app.extract import extract_transaction, might_be_transaction, validate


class FakeAI:
    def __init__(self, payload):
        self.payload = payload

    async def chat(self, *args, **kwargs):
        return self.payload


def test_cheap_gate_avoids_unnecessary_ai_calls():
    assert might_be_transaction("Chai 20")
    assert might_be_transaction("Notebook 120")
    assert not might_be_transaction("How much did I spend this month?")
    assert not might_be_transaction("Give me a savings plan")


def test_validate_builds_a_safe_parsed_transaction(config, db):
    today = date(2026, 11, 28)
    parsed = validate(
        {"type": "expense", "amount": "250", "description": "groceries",
         "category": "Groceries", "account": "Cash", "date": "2026-11-27",
         "time": "20:15", "merchant": "Local shop"},
        db, config, today,
    )
    assert parsed is not None
    assert parsed.amount == 250
    assert parsed.when == date(2026, 11, 27)
    assert parsed.time == "20:15"
    assert parsed.account == "Cash"
    assert parsed.category == "Groceries"


def test_invalid_or_unsafe_extraction_is_rejected(config, db):
    today = date(2026, 11, 28)
    assert validate({"type": "transfer", "amount": 0}, db, config, today) is None
    assert validate({"type": "hack", "amount": 100}, db, config, today) is None
    assert validate({"type": "expense", "amount": "999999999999999"}, db, config, today) is None
    transfer = validate({"type": "transfer", "amount": 100, "account": "Cash",
                         "to_account": "Cash"}, db, config, today)
    assert transfer is not None
    assert "transfer_accounts" in transfer.missing


def test_extraction_uses_structured_json(config, db):
    payload = '```json\n{"transaction": {"type": "expense", "amount": 120, "description": "notebook", "category": "Education", "account": "Cash", "date": "2026-11-28"}}\n```'
    parsed = asyncio.run(extract_transaction(FakeAI(payload), config, db, "Notebook 120",
                                             now=date(2026, 11, 28)))
    assert parsed is not None
    assert parsed.description == "notebook"
    assert parsed.category == "Education"
