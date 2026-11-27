import pytest

from app.core.pacing import response_delay_seconds


def test_short_messages_have_a_short_bounded_presentation_pause() -> None:
    delay = response_delay_seconds("Hi", "Hey!", minimum=0.4, maximum=3.0, jitter=0.0)
    assert 0.4 <= delay < 0.5


def test_longer_messages_get_a_longer_but_small_pause() -> None:
    short = response_delay_seconds("Hi", "Hey!", jitter=0.0)
    long = response_delay_seconds(
        "Please explain this architecture. " * 12,
        "Detailed answer. " * 30,
        jitter=0.0,
    )
    assert long > short
    assert 0.4 <= long <= 3.0


def test_pacing_never_exceeds_configured_limit() -> None:
    delay = response_delay_seconds("x" * 10000, "y" * 10000, maximum=2.0, jitter=1.0)
    assert delay == 2.0


def test_invalid_pacing_bounds_are_rejected() -> None:
    with pytest.raises(ValueError):
        response_delay_seconds("hi", "hello", minimum=3.0, maximum=2.0)
