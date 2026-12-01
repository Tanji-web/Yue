import pytest

from app.config import Settings, parse_id_list


def test_default_model_is_gemini_31_flash_lite() -> None:
    settings = Settings(_env_file=None)
    assert settings.gemini_model == "gemini-3.1-flash-lite"


def test_mock_is_the_default_inference_provider() -> None:
    settings = Settings(_env_file=None)
    assert settings.inference_provider == "mock"
    assert settings.outbound_provider_name == "mock"
    assert settings.outbound_provider_boundary == "local"
    assert settings.outbound_application_use_case == "professional"
    assert settings.outbound_application_use_case_confirmed is False


def test_inference_provider_is_normalized_and_validated() -> None:
    assert Settings(_env_file=None, inference_provider=" GOOGLE_GEMINI ").inference_provider == (
        "google_gemini"
    )
    assert Settings(_env_file=None, inference_provider="future-provider").inference_provider == (
        "future-provider"
    )
    with pytest.raises(ValueError, match="INFERENCE_PROVIDER"):
        Settings(_env_file=None, inference_provider="../provider")


def test_temperature_is_bounded() -> None:
    with pytest.raises(ValueError):
        Settings(_env_file=None, gemini_temperature=2.1)


def test_parse_id_list() -> None:
    assert parse_id_list("123, 456, ,789") == {123, 456, 789}


def test_guest_user_list_rejects_negative_ids() -> None:
    with pytest.raises(ValueError):
        parse_id_list("-123")


def test_group_list_can_include_negative_chat_ids() -> None:
    assert parse_id_list("-100123, -100456", allow_negative=True) == {-100123, -100456}


def test_blank_optional_telegram_values_are_ignored(tmp_path) -> None:
    env_file = tmp_path / ".env"
    env_file.write_text(
        "TELEGRAM_AI_POLICY_CLEARED=false\n"
        "TELEGRAM_API_ID=\n"
        "TELEGRAM_API_HASH=\n"
        "TELEGRAM_OWNER_USER_ID=\n",
        encoding="utf-8",
    )

    settings = Settings(_env_file=env_file)

    assert settings.telegram_api_id is None
    assert settings.telegram_api_hash is None
    assert settings.telegram_owner_user_id is None
    assert settings.telegram_ai_policy_cleared is False


def test_quiet_hours_and_pacing_defaults() -> None:
    settings = Settings(_env_file=None)
    assert settings.quiet_hours_enabled is True
    assert settings.quiet_hours_timezone == "Asia/Kolkata"
    assert settings.quiet_hours_start == "01:00"
    assert settings.quiet_hours_end == "05:00"
    assert settings.proactive_enabled is False
    assert settings.response_pacing_min_seconds == 0.4
    assert settings.response_pacing_max_seconds == 3.0


def test_invalid_quiet_hour_clock_is_rejected() -> None:
    with pytest.raises(ValueError):
        Settings(_env_file=None, quiet_hours_start="25:90")


def test_response_pacing_maximum_must_not_be_below_minimum() -> None:
    with pytest.raises(ValueError):
        Settings(
            _env_file=None,
            response_pacing_min_seconds=2.0,
            response_pacing_max_seconds=1.0,
        )


def test_group_ai_is_disabled_by_default_and_provider_is_explicit() -> None:
    settings = Settings(_env_file=None)
    assert settings.telegram_group_ai_enabled is False
    assert settings.telegram_group_provider == "google_gemini"


def test_group_ai_cannot_be_enabled_while_local_validation_is_enabled() -> None:
    with pytest.raises(ValueError, match="cannot both be true"):
        Settings(
            _env_file=None,
            telegram_group_ai_enabled=True,
            telegram_group_local_validation=True,
        )


def test_group_provider_is_restricted_to_supported_external_adapter() -> None:
    with pytest.raises(ValueError, match="currently supports only google_gemini"):
        Settings(_env_file=None, telegram_group_provider="openrouter")


def test_group_third_party_egress_is_disabled_by_default() -> None:
    settings = Settings(_env_file=None)
    assert settings.telegram_group_third_party_egress_enabled is False


def test_group_third_party_egress_requires_group_ai_switch() -> None:
    with pytest.raises(ValueError, match="requires TELEGRAM_GROUP_AI_ENABLED=true"):
        Settings(_env_file=None, telegram_group_third_party_egress_enabled=True)


def test_guest_dm_ai_and_egress_are_disabled_by_default() -> None:
    settings = Settings(_env_file=None)
    assert settings.telegram_guest_dm_ai_enabled is False
    assert settings.telegram_guest_dm_third_party_egress_enabled is False
    assert settings.telegram_guest_dm_provider == "google_gemini"


def test_guest_dm_egress_requires_guest_ai_switch() -> None:
    with pytest.raises(ValueError, match="requires TELEGRAM_GUEST_DM_AI_ENABLED=true"):
        Settings(_env_file=None, telegram_guest_dm_third_party_egress_enabled=True)


def test_guest_dm_provider_is_restricted_to_supported_external_adapter() -> None:
    with pytest.raises(ValueError, match="currently supports only google_gemini"):
        Settings(_env_file=None, telegram_guest_dm_provider="openrouter")
