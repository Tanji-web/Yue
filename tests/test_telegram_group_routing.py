from __future__ import annotations

from types import SimpleNamespace

import pytest

from app.telegram.group_routing import command_name, is_reply_to_yue, is_yue_mentioned


def test_group_command_accepts_unqualified_or_this_bots_suffix() -> None:
    assert command_name("/yue-enable", bot_username="YueTestBot") == "/yue-enable"
    assert command_name("/yue-enable@YueTestBot", bot_username="YueTestBot") == "/yue-enable"
    assert command_name("/yue-enable@AnotherBot", bot_username="YueTestBot") == ""


def test_yue_mention_matches_username_case_insensitively() -> None:
    assert is_yue_mentioned(
        text="Hello @YueTestBot, can you help?",
        username="YueTestBot",
        entities=(),
        yue_user_id=999,
    )
    assert not is_yue_mentioned(
        text="Hello @AnotherBot",
        username="YueTestBot",
        entities=(),
        yue_user_id=999,
    )


def test_yue_mention_name_entity_matches_only_yue_user_id() -> None:
    entity = SimpleNamespace(user_id=999)
    assert is_yue_mentioned(
        text="Can you help?",
        username=None,
        entities=[entity],
        yue_user_id=999,
    )
    assert not is_yue_mentioned(
        text="Can you help?",
        username=None,
        entities=[SimpleNamespace(user_id=998)],
        yue_user_id=999,
    )


class FakeReplyEvent:
    def __init__(self, *, reply_id: int | None, sender_id: int | None) -> None:
        self.chat_id = -300
        self.message = SimpleNamespace(reply_to_msg_id=reply_id)
        self.reply = (
            SimpleNamespace(sender_id=sender_id, chat_id=-300) if sender_id is not None else None
        )

    async def get_reply_message(self):
        return self.reply


@pytest.mark.parametrize(
    ("reply_id", "reply_sender", "expected"),
    [(None, None, False), (12, 999, True), (12, 998, False)],
)
async def test_reply_trigger_requires_reply_to_yue(reply_id, reply_sender, expected) -> None:
    event = FakeReplyEvent(reply_id=reply_id, sender_id=reply_sender)
    assert await is_reply_to_yue(event, yue_user_id=999) is expected


async def test_reply_trigger_rejects_a_yue_message_from_another_chat() -> None:
    event = FakeReplyEvent(reply_id=12, sender_id=999)
    event.reply.chat_id = -301
    assert not await is_reply_to_yue(event, yue_user_id=999)
