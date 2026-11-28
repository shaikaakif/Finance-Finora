"""Context assembly stays bounded and never truncates the current request."""

from __future__ import annotations

from dataclasses import replace

from app.context import ContextEngine, fts_query, query_terms
from app.db import Database


def test_query_terms_ignore_small_talk():
    terms = query_terms("How much did I spend on groceries this month?")
    assert "groceries" in terms
    assert "how" not in terms and "this" not in terms
    assert fts_query(["groceries", "month"]).startswith('"groceries"')


def test_context_build_keeps_current_message_and_respects_budget(tmp_path, config, db):
    conversation = db.ensure_conversation(4242)
    for i in range(50):
        db.add_message(conversation["id"], 4242, "user", f"History message {i} " + "detail " * 40)
    db.add_message(conversation["id"], 4242, "assistant", "Earlier answer " + "x" * 2000)
    current = "What did I spend on groceries in November? " + "context " * 100
    message_id = db.add_message(conversation["id"], 4242, "user", current)
    tight = replace(config, budgets=replace(config.budgets, total_input=1800, recent=400))
    packet = ContextEngine(tight, db, "Cash balance: ₹1,000. Monthly spend: ₹250.").build(
        conversation, message_id, current
    )
    assert packet.messages[-1]["content"] == current
    assert packet.current_message_tokens > 0
    assert packet.estimated_input_tokens > 0
    assert packet.recent_count < 10
    assert any(m["role"] == "system" for m in packet.messages)


def test_context_retrieves_relevant_memory(tmp_path, config, db):
    db.add_memory("preference", "I prefer budgeting with envelopes for groceries.")
    conversation = db.ensure_conversation(4242)
    message_id = db.add_message(conversation["id"], 4242, "user", "How is my groceries budget?")
    packet = ContextEngine(config, db, "No data.").build(conversation, message_id,
                                                         "How is my groceries budget?")
    assert packet.retrieved_count >= 1
    combined = "\n".join(m["content"] for m in packet.messages)
    assert "envelopes" in combined
