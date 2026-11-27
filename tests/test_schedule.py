from datetime import UTC, datetime, timedelta, timezone

from app.core.schedule import QuietHours, next_proactive_send_time, proactive_message_allowed

# Use India's fixed UTC+05:30 offset in test fixtures. Python on Windows may not
# have an IANA timezone database installed; QuietHours itself tests its own
# Asia/Kolkata ZoneInfo lookup and fixed-offset fallback.
IST = timezone(timedelta(hours=5, minutes=30), "IST")


def test_quiet_hours_block_proactive_messages_between_one_and_five_ist() -> None:
    policy = QuietHours()
    assert policy.contains(datetime(2026, 11, 22, 2, 0, tzinfo=IST))
    assert not policy.contains(datetime(2026, 11, 22, 5, 0, tzinfo=IST))
    assert not policy.contains(datetime(2026, 11, 22, 12, 0, tzinfo=IST))


def test_proactive_messaging_is_disabled_by_default() -> None:
    assert not proactive_message_allowed(
        datetime(2026, 11, 22, 12, 0, tzinfo=IST),
        proactive_enabled=False,
    )


def test_proactive_gate_blocks_during_quiet_hours_and_allows_outside() -> None:
    policy = QuietHours()
    assert not proactive_message_allowed(
        datetime(2026, 11, 22, 3, 0, tzinfo=IST),
        proactive_enabled=True,
        policy_cleared=True,
        quiet_hours=policy,
    )
    assert proactive_message_allowed(
        datetime(2026, 11, 22, 12, 0, tzinfo=IST),
        proactive_enabled=True,
        policy_cleared=True,
        quiet_hours=policy,
    )


def test_next_proactive_time_moves_to_quiet_window_end() -> None:
    now = datetime(2026, 11, 22, 2, 15, tzinfo=IST)
    assert next_proactive_send_time(now) == datetime(2026, 11, 22, 5, 0, tzinfo=IST)


def test_proactive_gate_requires_explicit_policy_clearance() -> None:
    assert not proactive_message_allowed(
        datetime(2026, 11, 22, 12, 0, tzinfo=IST),
        proactive_enabled=True,
        policy_cleared=False,
    )


def test_overnight_quiet_window_is_supported() -> None:
    policy = QuietHours(start="22:00", end="06:00")
    assert policy.contains(datetime(2026, 11, 22, 23, 0, tzinfo=IST))
    assert policy.contains(datetime(2026, 11, 22, 3, 0, tzinfo=IST))
    assert not policy.contains(datetime(2026, 11, 22, 12, 0, tzinfo=IST))
    assert policy.next_allowed_at(datetime(2026, 11, 22, 23, 0, tzinfo=IST)) == datetime(
        2026, 11, 23, 6, 0, tzinfo=IST
    )


def test_replies_are_not_blocked_by_proactive_quiet_hours_policy() -> None:
    # The gate deliberately applies only to proactive sends. Incoming messages
    # can still be answered during quiet hours.
    policy = QuietHours()
    assert policy.contains(datetime(2026, 11, 22, 2, 0, tzinfo=IST))
    assert not proactive_message_allowed(
        datetime(2026, 11, 22, 2, 0, tzinfo=IST),
        proactive_enabled=True,
        policy_cleared=True,
        quiet_hours=policy,
    )


def test_naive_datetime_is_rejected() -> None:
    policy = QuietHours()
    try:
        policy.contains(datetime(2026, 11, 22, 2, 0))
    except ValueError as exc:
        assert "timezone-aware" in str(exc)
    else:
        raise AssertionError("Expected naive datetime to be rejected")


def test_proactive_messages_are_never_allowed_to_guests_or_groups() -> None:
    outside_quiet_hours = datetime(2026, 11, 22, 12, 0, tzinfo=IST)
    assert not proactive_message_allowed(
        outside_quiet_hours,
        proactive_enabled=True,
        policy_cleared=True,
        recipient_audience="guest_dm",
    )
    assert not proactive_message_allowed(
        outside_quiet_hours,
        proactive_enabled=True,
        policy_cleared=True,
        recipient_audience="group",
    )


def test_default_timezone_converts_utc_to_india_standard_time() -> None:
    utc_time = datetime(2026, 11, 22, 2, 0, tzinfo=UTC)
    local_time = QuietHours().localize(utc_time)

    assert local_time.hour == 7
    assert local_time.minute == 30
    assert local_time.utcoffset() == timedelta(hours=5, minutes=30)
