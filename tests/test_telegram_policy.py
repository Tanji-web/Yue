from app.telegram.policy import evaluate_telegram_processing


def test_telegram_processing_fails_closed_without_policy_clearance() -> None:
    decision = evaluate_telegram_processing(
        policy_cleared=False,
        access_allowed=True,
        user_consent_active=True,
    )
    assert not decision.allowed
    assert "policy" in decision.reason.casefold()


def test_telegram_processing_fails_closed_without_access_authorization() -> None:
    decision = evaluate_telegram_processing(
        policy_cleared=True,
        access_allowed=False,
        user_consent_active=True,
    )
    assert not decision.allowed
    assert "authorized" in decision.reason.casefold()


def test_telegram_processing_fails_closed_without_scoped_user_consent() -> None:
    decision = evaluate_telegram_processing(
        policy_cleared=True,
        access_allowed=True,
        user_consent_active=False,
    )
    assert not decision.allowed
    assert "consent" in decision.reason.casefold()


def test_group_processing_fails_closed_without_verified_membership() -> None:
    decision = evaluate_telegram_processing(
        policy_cleared=True,
        access_allowed=True,
        user_consent_active=True,
        membership_snapshot_current=False,
        all_group_members_consented=True,
    )
    assert not decision.allowed
    assert "membership" in decision.reason.casefold()


def test_group_processing_fails_closed_when_any_member_lacks_consent() -> None:
    decision = evaluate_telegram_processing(
        policy_cleared=True,
        access_allowed=True,
        user_consent_active=True,
        membership_snapshot_current=True,
        all_group_members_consented=False,
    )
    assert not decision.allowed
    assert "group" in decision.reason.casefold()


def test_telegram_processing_allows_only_when_every_gate_passes() -> None:
    decision = evaluate_telegram_processing(
        policy_cleared=True,
        access_allowed=True,
        user_consent_active=True,
        membership_snapshot_current=True,
        all_group_members_consented=True,
    )
    assert decision.allowed
