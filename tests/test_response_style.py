import pytest

from app.core.response_style import inter_message_delay_seconds, split_telegram_reply


def test_empty_reply_produces_no_bubbles() -> None:
    assert split_telegram_reply(" \n  ") == []


def test_single_paragraph_stays_one_message() -> None:
    assert split_telegram_reply("Hey, you're back. I like that username.") == [
        "Hey, you're back. I like that username."
    ]


def test_distinct_paragraphs_become_separate_bubbles() -> None:
    assert split_telegram_reply("I choose Yue_Regnant.\n\nIt sounds elegant.") == [
        "I choose Yue_Regnant.",
        "It sounds elegant.",
    ]


def test_bubble_count_is_capped_for_normal_paragraphs() -> None:
    reply = "First thought.\n\nSecond thought.\n\nThird thought.\n\nFourth thought."
    result = split_telegram_reply(reply, max_messages=3)
    assert len(result) == 3
    assert result[-1] == "Third thought.\n\nFourth thought."


def test_oversized_message_is_split_below_telegram_limit() -> None:
    reply = "This is a sentence that should be kept together. " * 100
    result = split_telegram_reply(reply, max_chars=300)
    assert len(result) > 1
    assert all(len(item) <= 300 for item in result)
    assert "".join(result).replace(" ", "") == reply.replace(" ", "")


def test_gap_is_short_and_bounded() -> None:
    assert 0.8 <= inter_message_delay_seconds("Hi") <= 2.0
    assert inter_message_delay_seconds("word " * 200) == 2.0


def test_invalid_limits_are_rejected() -> None:
    with pytest.raises(ValueError):
        split_telegram_reply("hello", max_chars=50)
    with pytest.raises(ValueError):
        split_telegram_reply("hello", max_messages=0)
