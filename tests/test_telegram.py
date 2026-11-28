"""Telegram helpers: authorization, splitting and status plans."""

from __future__ import annotations

from types import SimpleNamespace

from app.telegram_bot import is_authorized, split_message, status_plan


def _update(user_id=4242, chat_type="private"):
    return SimpleNamespace(
        effective_user=SimpleNamespace(id=user_id),
        effective_chat=SimpleNamespace(type=chat_type, id=user_id),
    )


def test_authorization_requires_private_allowlisted_user(config):
    assert is_authorized(_update(), config)
    assert not is_authorized(_update(user_id=9999), config)
    assert not is_authorized(_update(chat_type="group"), config)


def test_short_response_stays_one_message():
    assert split_message("Short answer.") == ["Short answer."]


def test_long_response_splits_within_limit():
    paragraphs = [f"Section {i}\n" + ("financial detail " * 60) for i in range(30)]
    chunks = split_message("\n\n".join(paragraphs))
    assert len(chunks) > 1
    assert all(len(chunk) <= 3800 for chunk in chunks)
    assert all(chunk.strip() for chunk in chunks)


def test_long_sections_split_naturally_but_short_stays():
    section = ("This section explains one part of the financial picture in a calm, "
               "useful sentence. " * 5).strip()
    text = "\n\n".join([section, section, section])
    assert len(text) < 3800
    chunks = split_message(text)
    assert 1 < len(chunks) <= 3
    assert "\n\n".join(chunks) == text
    assert all(chunk.strip() for chunk in chunks)


def test_code_block_is_not_carelessly_split():
    body = "\n".join(f"line {i}: " + "x" * 80 for i in range(80))
    chunks = split_message("```\n" + body + "\n```")
    assert len(chunks) > 1
    for chunk in chunks:
        assert chunk.startswith("```") and chunk.rstrip().endswith("```")


def test_status_plans_are_relevant():
    assert status_plan("/start") is None
    assert any("file" in line.lower() for line in status_plan("Create a PDF report"))
    assert any("transaction" in line.lower() for line in status_plan("Spent 250 on food"))
    assert status_plan("hello")[0].startswith("🧠")
