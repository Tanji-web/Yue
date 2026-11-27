from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class TelegramProcessingDecision:
    allowed: bool
    reason: str


def evaluate_telegram_processing(
    *,
    policy_cleared: bool,
    access_allowed: bool,
    user_consent_active: bool,
    membership_snapshot_current: bool = True,
    all_group_members_consented: bool = True,
) -> TelegramProcessingDecision:
    """Fail-closed content gate; authorization and consent are independent checks.

    For private DMs, the membership arguments may remain at their defaults.
    For groups, the caller must pass the result of a fresh membership sync and
    require active consent from every current participant.
    """
    if not policy_cleared:
        return TelegramProcessingDecision(
            False,
            "Telegram AI-processing policy has not been cleared; message processing is disabled.",
        )
    if not access_allowed:
        return TelegramProcessingDecision(
            False,
            "This sender or chat is not authorized by the configured access policy.",
        )
    if not membership_snapshot_current:
        return TelegramProcessingDecision(
            False,
            "Current group membership has not been verified; group processing is paused.",
        )
    if not all_group_members_consented:
        return TelegramProcessingDecision(
            False,
            "A current group member lacks active consent; group processing is paused.",
        )
    if not user_consent_active:
        return TelegramProcessingDecision(
            False,
            "Active consent for this user in this exact Telegram chat is missing.",
        )
    return TelegramProcessingDecision(
        True,
        "Policy clearance, access authorization and scoped consent checks passed.",
    )
