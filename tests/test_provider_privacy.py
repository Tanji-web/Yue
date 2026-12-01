from datetime import date, timedelta

import pytest

from app.config import Settings
from app.inference.privacy import (
    DataClassification,
    ProviderPrivacyProfile,
    classify_message_data,
    evaluate_data_egress,
    evaluate_group_third_party_egress,
    evaluate_guest_dm_third_party_egress,
    format_privacy_status,
    provider_profile_from_settings,
)


def _profile(**overrides) -> ProviderPrivacyProfile:
    values = {
        "provider_id": "test-provider",
        "account_tier": "paid",
        "boundary": "external",
        "application_use_case": "consumer",
        "application_use_case_confirmed": True,
        "policy_reviewed": True,
        "policy_url": "https://example.test/privacy",
        "policy_revision": "2026-11-test",
        "valid_until": date.today() + timedelta(days=30),
        "consumer_use_allowed": True,
        "developer_eligibility_confirmed": True,
        "audience_eligibility_confirmed": True,
        "training_status": "not_used",
        "human_review_status": "not_possible",
        "human_review_disclosed": False,
        "retention_days": 0,
        "retention_verified": True,
        "max_retention_days": 0,
        "allowed_classifications": frozenset({DataClassification.PERSONAL}),
        "retention_mode": "exact_days",
        "retention_uncertainty_accepted": False,
        "image_egress_enabled": False,
    }
    values.update(overrides)
    return ProviderPrivacyProfile(**values)


def _evaluate(profile: ProviderPrivacyProfile, **kwargs):
    return evaluate_data_egress(
        profile=profile,
        actual_provider_id="test-provider",
        actual_provider_boundary=profile.boundary,
        classification=DataClassification.PERSONAL,
        **kwargs,
    )


def test_default_settings_fail_closed_for_external_personal_data() -> None:
    settings = Settings(_env_file=None)
    profile = provider_profile_from_settings(settings)
    result = evaluate_data_egress(
        profile=profile,
        actual_provider_id="google_gemini",
        actual_provider_boundary="external",
        classification=DataClassification.PERSONAL,
    )
    assert not result.allowed
    assert "does not match" in result.reason


def test_google_gemini_consumer_use_is_blocked_when_not_permitted() -> None:
    profile = _profile(
        provider_id="google_gemini",
        application_use_case="consumer",
        application_use_case_confirmed=True,
        consumer_use_allowed=False,
    )
    result = evaluate_data_egress(
        profile=profile,
        actual_provider_id="google_gemini",
        actual_provider_boundary="external",
        classification=DataClassification.PERSONAL,
    )
    assert not result.allowed
    assert "consumer use case" in result.reason


def test_unknown_application_use_case_is_rejected() -> None:
    profile = _profile(application_use_case="personal_project")
    result = _evaluate(profile)
    assert not result.allowed
    assert "must be identified" in result.reason


def test_professional_project_use_requires_provider_confirmation() -> None:
    profile = _profile(
        provider_id="google_gemini",
        application_use_case="professional",
        application_use_case_confirmed=False,
        consumer_use_allowed=False,
    )
    result = evaluate_data_egress(
        profile=profile,
        actual_provider_id="google_gemini",
        actual_provider_boundary="external",
        classification=DataClassification.PERSONAL,
    )
    assert not result.allowed
    assert "use case has not been recorded" in result.reason


def test_confirmed_professional_use_can_pass_otherwise_complete_profile() -> None:
    profile = _profile(
        provider_id="google_gemini",
        application_use_case="professional",
        application_use_case_confirmed=True,
        consumer_use_allowed=False,
    )
    result = evaluate_data_egress(
        profile=profile,
        actual_provider_id="google_gemini",
        actual_provider_boundary="external",
        classification=DataClassification.PERSONAL,
    )
    assert result.allowed


def test_provider_adapter_identity_must_match_profile() -> None:
    result = evaluate_data_egress(
        profile=_profile(),
        actual_provider_id="different-provider",
        actual_provider_boundary="external",
        classification=DataClassification.PERSONAL,
    )
    assert not result.allowed
    assert "does not match" in result.reason


def test_gemini_cannot_be_misconfigured_as_a_local_provider() -> None:
    profile = _profile(provider_id="google_gemini", boundary="local")
    result = evaluate_data_egress(
        profile=profile,
        actual_provider_id="google_gemini",
        actual_provider_boundary="external",
        classification=DataClassification.PERSONAL,
    )
    assert not result.allowed
    assert "data boundary does not match" in result.reason


def test_expired_policy_review_is_denied() -> None:
    profile = _profile(valid_until=date.today() - timedelta(days=1))
    result = _evaluate(profile)
    assert not result.allowed
    assert "expired" in result.reason


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("developer_eligibility_confirmed", False),
        ("audience_eligibility_confirmed", False),
        ("training_status", "unknown"),
        ("training_status", "may_be_used"),
        ("human_review_status", "unknown"),
        ("retention_verified", False),
        ("retention_days", None),
        ("retention_days", 31),
    ],
)
def test_unverified_privacy_facts_fail_closed(field: str, value) -> None:
    profile = _profile(**{field: value})
    result = _evaluate(profile)
    assert not result.allowed


def test_possible_human_review_must_be_disclosed() -> None:
    profile = _profile(human_review_status="possible", human_review_disclosed=False)
    result = _evaluate(profile)
    assert not result.allowed
    assert "not been disclosed" in result.reason


def test_third_party_content_requires_exact_scope_consent() -> None:
    profile = _profile(
        allowed_classifications=frozenset({DataClassification.THIRD_PARTY}),
    )
    denied = evaluate_data_egress(
        profile=profile,
        actual_provider_id="test-provider",
        actual_provider_boundary="external",
        classification=DataClassification.THIRD_PARTY,
    )
    allowed = evaluate_data_egress(
        profile=profile,
        actual_provider_id="test-provider",
        actual_provider_boundary="external",
        classification=DataClassification.THIRD_PARTY,
        third_party_context_consent=True,
    )
    assert not denied.allowed
    assert "exact context" in denied.reason
    assert allowed.allowed


def test_sensitive_data_requires_explicit_allowlist() -> None:
    profile = _profile(allowed_classifications=frozenset({DataClassification.PERSONAL}))
    denied = evaluate_data_egress(
        profile=profile,
        actual_provider_id="test-provider",
        actual_provider_boundary="external",
        classification=DataClassification.SENSITIVE,
    )
    assert not denied.allowed


def test_unknown_classification_is_denied() -> None:
    result = evaluate_data_egress(
        profile=_profile(),
        actual_provider_id="test-provider",
        actual_provider_boundary="external",
        classification="not-a-real-classification",
    )
    assert not result.allowed


def test_verified_profile_can_allow_personal_data_with_zero_retention() -> None:
    result = _evaluate(_profile())
    assert result.allowed


def test_local_backend_does_not_require_external_provider_terms() -> None:
    profile = _profile(boundary="local")
    result = evaluate_data_egress(
        profile=profile,
        actual_provider_id="test-provider",
        actual_provider_boundary="local",
        classification=DataClassification.PERSONAL,
    )
    assert result.allowed
    assert "no provider egress" in result.reason


def test_settings_reject_invalid_classification_lists() -> None:
    with pytest.raises(ValueError, match="OUTBOUND_ALLOWED_CLASSIFICATIONS"):
        Settings(_env_file=None, outbound_allowed_classifications="personal,secret")


def test_local_backend_still_requires_third_party_context_consent() -> None:
    profile = _profile(
        boundary="local",
        allowed_classifications=frozenset({DataClassification.THIRD_PARTY}),
    )
    result = evaluate_data_egress(
        profile=profile,
        actual_provider_id="test-provider",
        actual_provider_boundary="local",
        classification=DataClassification.THIRD_PARTY,
    )
    assert not result.allowed
    assert "exact context" in result.reason


def test_sensitive_text_classifier_flags_common_secret_markers() -> None:
    assert (
        classify_message_data(
            audience="owner_private", text="My API key is sk-abcdefghijklmnop123456"
        )
        is DataClassification.SENSITIVE
    )
    assert (
        classify_message_data(audience="guest_dm", text="My Aadhaar number is in this message")
        is DataClassification.SENSITIVE
    )


def test_sensitive_text_classifier_keeps_ordinary_owner_chat_personal() -> None:
    assert (
        classify_message_data(audience="owner_private", text="I want to discuss my project plans")
        is DataClassification.PERSONAL
    )


def test_sensitive_text_classifier_keeps_unknown_audience_unknown() -> None:
    assert (
        classify_message_data(audience="unknown", text="Hello there") is DataClassification.UNKNOWN
    )


def test_sensitive_data_is_never_egressed_even_when_profile_lists_it() -> None:
    profile = _profile(
        allowed_classifications=frozenset({DataClassification.SENSITIVE}),
    )
    result = evaluate_data_egress(
        profile=profile,
        actual_provider_id="test-provider",
        actual_provider_boundary="external",
        classification=DataClassification.SENSITIVE,
    )
    assert not result.allowed
    assert "not sent to external providers" in result.reason


def test_privacy_status_reports_each_data_classification_without_network_access() -> None:
    settings = Settings(
        _env_file=None,
        outbound_provider_name="google_gemini",
        outbound_provider_tier="free",
        outbound_provider_boundary="external",
        outbound_application_use_case_confirmed=True,
        outbound_allowed_classifications="public",
    )

    status = format_privacy_status(
        settings,
        actual_provider_id="google_gemini",
        actual_provider_boundary="external",
    )

    assert "Public-content egress: BLOCKED" in status
    assert "Personal-data egress: BLOCKED" in status
    assert "Third-party egress (assuming exact consent): BLOCKED" in status
    assert "Sensitive-content egress: BLOCKED" in status
    assert "current terms have not been reviewed" in status


def test_google_gemini_free_tier_cannot_send_personal_data() -> None:
    profile = _profile(provider_id="google_gemini", account_tier="free")
    result = evaluate_data_egress(
        profile=profile,
        actual_provider_id="google_gemini",
        actual_provider_boundary="external",
        classification=DataClassification.PERSONAL,
    )
    assert not result.allowed
    assert "Paid-tier API project" in result.reason


def test_google_gemini_paid_tier_allows_owner_personal_data_when_paid_terms_are_accepted() -> None:
    profile = _profile(
        provider_id="google_gemini",
        account_tier="paid",
        application_use_case="professional",
        retention_days=None,
        retention_verified=True,
        retention_mode="limited_unspecified",
        retention_uncertainty_accepted=True,
        human_review_status="possible",
        human_review_disclosed=True,
    )
    result = evaluate_data_egress(
        profile=profile,
        actual_provider_id="google_gemini",
        actual_provider_boundary="external",
        classification=DataClassification.PERSONAL,
    )
    assert result.allowed


def test_limited_unspecified_retention_requires_explicit_owner_acceptance() -> None:
    profile = _profile(
        provider_id="google_gemini",
        account_tier="paid",
        application_use_case="professional",
        retention_days=None,
        retention_verified=True,
        retention_mode="limited_unspecified",
        retention_uncertainty_accepted=False,
        human_review_status="possible",
        human_review_disclosed=True,
    )
    result = evaluate_data_egress(
        profile=profile,
        actual_provider_id="google_gemini",
        actual_provider_boundary="external",
        classification=DataClassification.PERSONAL,
    )
    assert not result.allowed
    assert "owner acceptance" in result.reason


def test_limited_unspecified_retention_rejects_a_fabricated_exact_duration() -> None:
    profile = _profile(
        provider_id="google_gemini",
        account_tier="paid",
        application_use_case="professional",
        retention_days=0,
        retention_verified=True,
        retention_mode="limited_unspecified",
        retention_uncertainty_accepted=True,
        human_review_status="possible",
        human_review_disclosed=True,
    )
    result = evaluate_data_egress(
        profile=profile,
        actual_provider_id="google_gemini",
        actual_provider_boundary="external",
        classification=DataClassification.PERSONAL,
    )
    assert not result.allowed
    assert "fabricated exact retention" in result.reason


def test_gemini_paid_tier_still_cannot_send_third_party_without_allowlist_and_consent() -> None:
    profile = _profile(
        provider_id="google_gemini",
        account_tier="paid",
        application_use_case="professional",
        retention_days=None,
        retention_verified=True,
        retention_mode="limited_unspecified",
        retention_uncertainty_accepted=True,
        human_review_status="possible",
        human_review_disclosed=True,
        allowed_classifications=frozenset({DataClassification.PERSONAL}),
    )
    result = evaluate_data_egress(
        profile=profile,
        actual_provider_id="google_gemini",
        actual_provider_boundary="external",
        classification=DataClassification.THIRD_PARTY,
        third_party_context_consent=True,
    )
    assert not result.allowed
    assert "does not permit third_party" in result.reason


def test_gemini_paid_tier_still_never_sends_sensitive_content() -> None:
    profile = _profile(
        provider_id="google_gemini",
        account_tier="paid",
        application_use_case="professional",
        retention_days=None,
        retention_verified=True,
        retention_mode="limited_unspecified",
        retention_uncertainty_accepted=True,
        human_review_status="possible",
        human_review_disclosed=True,
        allowed_classifications=frozenset(
            {DataClassification.PERSONAL, DataClassification.SENSITIVE}
        ),
    )
    result = evaluate_data_egress(
        profile=profile,
        actual_provider_id="google_gemini",
        actual_provider_boundary="external",
        classification=DataClassification.SENSITIVE,
    )
    assert not result.allowed
    assert "Sensitive content" in result.reason


def test_provider_profile_from_settings_loads_retention_and_image_controls() -> None:
    settings = Settings(
        _env_file=None,
        outbound_provider_name="google_gemini",
        outbound_provider_tier="paid",
        outbound_provider_boundary="external",
        outbound_retention_mode="limited_unspecified",
        outbound_retention_verified=True,
        outbound_retention_uncertainty_accepted=True,
        outbound_image_egress_enabled=False,
        outbound_allowed_classifications="public,personal",
    )
    profile = provider_profile_from_settings(settings)
    assert profile.retention_mode == "limited_unspecified"
    assert profile.retention_uncertainty_accepted is True
    assert profile.image_egress_enabled is False


def test_privacy_status_discloses_limited_unspecified_retention_and_disabled_images() -> None:
    settings = Settings(
        _env_file=None,
        outbound_provider_name="google_gemini",
        outbound_provider_tier="paid",
        outbound_provider_boundary="external",
        outbound_application_use_case="professional",
        outbound_application_use_case_confirmed=True,
        outbound_data_policy_reviewed=True,
        outbound_data_policy_url="https://ai.google.dev/gemini-api/terms",
        outbound_data_policy_revision="terms-effective-2026-03-23",
        outbound_data_policy_valid_until=date.today() + timedelta(days=30),
        outbound_consumer_use_allowed=False,
        outbound_developer_eligibility_confirmed=True,
        outbound_audience_eligibility_confirmed=True,
        outbound_training_status="not_used",
        outbound_human_review_status="possible",
        outbound_human_review_disclosed=True,
        outbound_retention_days=None,
        outbound_retention_verified=True,
        outbound_retention_mode="limited_unspecified",
        outbound_retention_uncertainty_accepted=True,
        outbound_allowed_classifications="public,personal",
    )
    status = format_privacy_status(
        settings,
        actual_provider_id="google_gemini",
        actual_provider_boundary="external",
    )
    assert "not used to improve provider products" in status
    assert "exact duration not published" in status
    assert "NOT ZDR" in status
    assert "Image egress: DISABLED" in status
    assert "Personal-data egress: AVAILABLE" in status
    assert "Third-party egress (assuming exact consent): BLOCKED" in status
    assert "Sensitive-content egress: BLOCKED" in status


def test_unknown_retention_mode_is_rejected() -> None:
    with pytest.raises(ValueError, match="OUTBOUND_RETENTION_MODE"):
        Settings(_env_file=None, outbound_retention_mode="whatever")


def _approved_group_gemini_settings(**overrides) -> Settings:
    values = {
        "inference_provider": "google_gemini",
        "telegram_group_ai_enabled": True,
        "telegram_group_third_party_egress_enabled": False,
        "outbound_provider_name": "google_gemini",
        "outbound_provider_tier": "paid",
        "outbound_provider_boundary": "external",
        "outbound_application_use_case": "professional",
        "outbound_application_use_case_confirmed": True,
        "outbound_data_policy_reviewed": True,
        "outbound_data_policy_url": "https://ai.google.dev/gemini-api/terms",
        "outbound_data_policy_revision": "terms-effective-2026-03-23",
        "outbound_data_policy_valid_until": date.today() + timedelta(days=30),
        "outbound_consumer_use_allowed": False,
        "outbound_developer_eligibility_confirmed": True,
        "outbound_audience_eligibility_confirmed": True,
        "outbound_training_status": "not_used",
        "outbound_human_review_status": "possible",
        "outbound_human_review_disclosed": True,
        "outbound_retention_days": None,
        "outbound_retention_verified": True,
        "outbound_retention_mode": "limited_unspecified",
        "outbound_retention_uncertainty_accepted": True,
        "outbound_allowed_classifications": "public,personal",
    }
    values.update(overrides)
    return Settings(_env_file=None, **values)


def test_group_third_party_egress_is_blocked_without_group_only_switch() -> None:
    settings = _approved_group_gemini_settings()
    result = evaluate_group_third_party_egress(
        settings,
        actual_provider_id="google_gemini",
        actual_provider_boundary="external",
        third_party_context_consent=True,
    )
    assert not result.allowed
    assert "group-only third-party egress switch is disabled" in result.reason


def test_group_only_override_does_not_widen_global_third_party_allowlist() -> None:
    settings = _approved_group_gemini_settings(
        telegram_group_third_party_egress_enabled=True,
    )
    group_result = evaluate_group_third_party_egress(
        settings,
        actual_provider_id="google_gemini",
        actual_provider_boundary="external",
        third_party_context_consent=True,
    )
    global_result = evaluate_data_egress(
        profile=provider_profile_from_settings(settings),
        actual_provider_id="google_gemini",
        actual_provider_boundary="external",
        classification=DataClassification.THIRD_PARTY,
        third_party_context_consent=True,
    )

    assert group_result.allowed
    assert not global_result.allowed
    assert "does not permit third_party" in global_result.reason


def test_group_only_override_still_requires_exact_scope_participant_consent() -> None:
    settings = _approved_group_gemini_settings(
        telegram_group_third_party_egress_enabled=True,
    )
    result = evaluate_group_third_party_egress(
        settings,
        actual_provider_id="google_gemini",
        actual_provider_boundary="external",
        third_party_context_consent=False,
    )
    assert not result.allowed
    assert "consent for every affected person" in result.reason


def test_group_messages_have_a_separate_classification_from_guest_dm_messages() -> None:
    assert (
        classify_message_data(audience="guest_dm", text="Hello")
        is DataClassification.GUEST_DM_THIRD_PARTY
    )
    assert (
        classify_message_data(audience="group", text="Hello")
        is DataClassification.GROUP_THIRD_PARTY
    )


def _approved_guest_dm_gemini_settings(**overrides) -> Settings:
    values = {
        "inference_provider": "google_gemini",
        "telegram_guest_dm_ai_enabled": True,
        "telegram_guest_dm_third_party_egress_enabled": False,
        "outbound_provider_name": "google_gemini",
        "outbound_provider_tier": "paid",
        "outbound_provider_boundary": "external",
        "outbound_application_use_case": "professional",
        "outbound_application_use_case_confirmed": True,
        "outbound_data_policy_reviewed": True,
        "outbound_data_policy_url": "https://ai.google.dev/gemini-api/terms",
        "outbound_data_policy_revision": "terms-effective-2026-03-23",
        "outbound_data_policy_valid_until": date.today() + timedelta(days=30),
        "outbound_consumer_use_allowed": False,
        "outbound_developer_eligibility_confirmed": True,
        "outbound_audience_eligibility_confirmed": True,
        "outbound_training_status": "not_used",
        "outbound_human_review_status": "possible",
        "outbound_human_review_disclosed": True,
        "outbound_retention_days": None,
        "outbound_retention_verified": True,
        "outbound_retention_mode": "limited_unspecified",
        "outbound_retention_uncertainty_accepted": True,
        "outbound_allowed_classifications": "public,personal",
    }
    values.update(overrides)
    return Settings(_env_file=None, **values)


def test_guest_dm_third_party_egress_is_blocked_without_guest_only_switch() -> None:
    settings = _approved_guest_dm_gemini_settings()
    result = evaluate_guest_dm_third_party_egress(
        settings,
        actual_provider_id="google_gemini",
        actual_provider_boundary="external",
        third_party_context_consent=True,
    )
    assert not result.allowed
    assert "guest-DM third-party egress switch is disabled" in result.reason


def test_guest_dm_only_override_does_not_widen_global_or_group_egress() -> None:
    settings = _approved_guest_dm_gemini_settings(
        telegram_guest_dm_third_party_egress_enabled=True,
        telegram_group_ai_enabled=True,
        telegram_group_third_party_egress_enabled=False,
    )
    guest_result = evaluate_guest_dm_third_party_egress(
        settings,
        actual_provider_id="google_gemini",
        actual_provider_boundary="external",
        third_party_context_consent=True,
    )
    global_result = evaluate_data_egress(
        profile=provider_profile_from_settings(settings),
        actual_provider_id="google_gemini",
        actual_provider_boundary="external",
        classification=DataClassification.THIRD_PARTY,
        third_party_context_consent=True,
    )
    group_result = evaluate_group_third_party_egress(
        settings,
        actual_provider_id="google_gemini",
        actual_provider_boundary="external",
        third_party_context_consent=True,
    )

    assert guest_result.allowed
    assert guest_result.classification is DataClassification.GUEST_DM_THIRD_PARTY
    assert not global_result.allowed
    assert not group_result.allowed


def test_guest_dm_override_still_requires_exact_guest_consent() -> None:
    settings = _approved_guest_dm_gemini_settings(
        telegram_guest_dm_third_party_egress_enabled=True,
    )
    result = evaluate_guest_dm_third_party_egress(
        settings,
        actual_provider_id="google_gemini",
        actual_provider_boundary="external",
        third_party_context_consent=False,
    )
    assert not result.allowed
    assert "consent for every affected person" in result.reason
