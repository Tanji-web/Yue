from app.telegram.access import evaluate_telegram_access


def test_owner_is_authorized_only_in_matching_private_chat() -> None:
    decision = evaluate_telegram_access(
        sender_user_id=100,
        chat_id=100,
        chat_type="private",
        owner_user_id=100,
    )
    assert decision.allowed
    assert decision.is_owner
    assert decision.audience == "owner_private"
    assert decision.scope_key == "owner:telegram"

    mismatch = evaluate_telegram_access(
        sender_user_id=100,
        chat_id=200,
        chat_type="private",
        owner_user_id=100,
    )
    assert not mismatch.allowed
    assert not mismatch.is_owner


def test_guest_dm_requires_its_own_allowlist() -> None:
    allowed = evaluate_telegram_access(
        sender_user_id=200,
        chat_id=200,
        chat_type="private",
        owner_user_id=100,
        allowed_dm_user_ids={200},
    )
    assert allowed.allowed
    assert not allowed.is_owner
    assert allowed.audience == "guest_dm"
    assert allowed.scope_key == "guest:telegram:200"

    denied = evaluate_telegram_access(
        sender_user_id=200,
        chat_id=200,
        chat_type="private",
        owner_user_id=100,
        allowed_group_ids={-300},
    )
    assert not denied.allowed


def test_group_allowlist_does_not_grant_guest_dm_access() -> None:
    group = evaluate_telegram_access(
        sender_user_id=200,
        chat_id=-300,
        chat_type="supergroup",
        owner_user_id=100,
        allowed_group_ids={-300},
    )
    assert group.allowed
    assert group.audience == "group"
    assert not group.is_owner
    assert group.scope_key == "group:telegram:-300"

    guest_dm = evaluate_telegram_access(
        sender_user_id=200,
        chat_id=200,
        chat_type="private",
        owner_user_id=100,
        allowed_group_ids={-300},
    )
    assert not guest_dm.allowed


def test_owner_in_group_does_not_receive_owner_private_scope() -> None:
    decision = evaluate_telegram_access(
        sender_user_id=100,
        chat_id=-300,
        chat_type="group",
        owner_user_id=100,
        allowed_group_ids={-300},
    )
    assert decision.allowed
    assert not decision.is_owner
    assert decision.audience == "group"


def test_unapproved_groups_and_unsupported_chat_types_are_denied() -> None:
    unapproved = evaluate_telegram_access(
        sender_user_id=200,
        chat_id=-999,
        chat_type="group",
        owner_user_id=100,
        allowed_group_ids={-300},
    )
    unsupported = evaluate_telegram_access(
        sender_user_id=200,
        chat_id=-300,
        chat_type="channel",
        owner_user_id=100,
        allowed_group_ids={-300},
    )
    assert not unapproved.allowed
    assert not unsupported.allowed
