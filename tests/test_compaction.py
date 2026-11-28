"""Compaction keeps durable memory and never deletes raw messages."""

from __future__ import annotations

import asyncio
from dataclasses import replace

from app.compaction import Compactor
from app.config import Config
from app.db import Database


class FakeCompactorClient:
    async def chat(self, messages, **kwargs):
        assert kwargs["request_type"] == "compaction"
        return (
            '{"summary": "User is saving for a laptop and prefers short answers.",'
            ' "active_state": {"current_focus": "Laptop goal", "pending_actions": "None.",'
            ' "open_questions": "Target date?"},'
            ' "memories": [{"category": "goal", "content": "Saving for a laptop",'
            ' "importance": 0.9, "confidence": 0.8},'
            ' {"category": "bogus", "content": "x"}]}'
        )


def test_compaction_stores_memories_and_advances_pointer(config: Config, db: Database):
    config = replace(config, recent_window=2, compact_min_eligible=2)
    conversation = db.ensure_conversation(4242)
    for index in range(6):
        db.add_message(conversation["id"], 4242, "user" if index % 2 == 0 else "assistant",
                       f"Message {index} with enough words to be meaningful context.")
    compactor = Compactor(config, db, FakeCompactorClient())
    result = asyncio.run(compactor.compact(conversation))
    assert result is not None
    assert result.memories_added == 1
    assert db.search_memories("laptop")
    assert db.search_archive("Message 0")
    updated = db.ensure_conversation(4242)
    assert updated["compacted_through_id"] == result.through_id
    remaining = db.get_uncompacted_messages(conversation["id"], updated["compacted_through_id"])
    assert len(remaining) == 2
    active = db.get_active_state()
    assert active["current_focus"] == "Laptop goal"


def test_compaction_threshold_requires_enough_eligible_tokens(config: Config, db: Database):
    config = replace(config, recent_window=2, compact_min_eligible=2,
                     budgets=replace(config.budgets, recent=50),
                     deepseek_api_key="sk-test-compaction")
    conversation = db.ensure_conversation(4242)
    for index in range(4):
        db.add_message(conversation["id"], 4242, "user", f"Short message {index}.")
    compactor = Compactor(config, db, FakeCompactorClient())
    assert compactor.needs_compaction(conversation) is False
    db.add_message(conversation["id"], 4242, "user", "A longer message. " * 30)
    assert compactor.needs_compaction(conversation) is True
