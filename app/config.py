from __future__ import annotations

import os
import re
from datetime import date
from pathlib import Path

from pydantic import SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


def default_data_dir() -> Path:
    """Keep personal state outside the source checkout and OneDrive by default."""
    local_app_data = os.getenv("LOCALAPPDATA")
    if local_app_data:
        return Path(local_app_data) / "Yue"
    return Path.home() / ".local" / "share" / "yue"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
        # Blank optional entries in .env (for features not configured yet)
        # must behave like missing values, not invalid integers/secrets.
        env_ignore_empty=True,
    )

    # Provider selection is independent from Yue's conversation and memory logic.
    # The zero-network mock is the safe default; external providers are opt-in.
    inference_provider: str = "mock"

    gemini_api_key: SecretStr | None = None
    gemini_model: str = "gemini-3.1-flash-lite"
    gemini_temperature: float = 0.9
    gemini_max_output_tokens: int = 600

    database_path: Path = default_data_dir() / "yue.sqlite3"
    personality_path: Path = Path("personality.md")
    log_level: str = "INFO"
    context_message_limit: int = 16
    context_char_budget: int = 12_000
    memory_retrieval_limit: int = 5

    # Proactive messaging is opt-in and remains disabled until a compliant
    # Telegram message handler/scheduler is implemented and policy-cleared.
    proactive_enabled: bool = False
    quiet_hours_enabled: bool = True
    quiet_hours_timezone: str = "Asia/Kolkata"
    quiet_hours_start: str = "01:00"
    quiet_hours_end: str = "05:00"

    # Small, content-sensitive presentation pacing. This is not a human-
    # availability simulator and never introduces multi-minute/hour delays.
    response_pacing_enabled: bool = True
    response_pacing_min_seconds: float = 0.4
    response_pacing_max_seconds: float = 3.0

    telegram_ai_policy_cleared: bool = False
    telegram_api_id: int | None = None
    telegram_api_hash: SecretStr | None = None
    telegram_phone: str | None = None
    telegram_owner_user_id: int | None = None
    telegram_allowed_dm_user_ids: str = ""
    telegram_allowed_group_ids: str = ""
    # Guest-DM inference is isolated from the owner's private provider and defaults
    # to a deterministic local Mock. External guest-DM AI requires two explicit switches.
    telegram_guest_dm_ai_enabled: bool = False
    telegram_guest_dm_third_party_egress_enabled: bool = False
    telegram_guest_dm_provider: str = "google_gemini"
    # Group inference is isolated from the owner's private provider. The safe default is
    # a separate local Mock adapter; external group AI requires an explicit second switch.
    telegram_group_local_validation: bool = False
    telegram_group_ai_enabled: bool = False
    # Separate, group-only opt-in for third-party content egress. This does not
    # widen the global owner/guest-DM provider classification allowlist.
    telegram_group_third_party_egress_enabled: bool = False
    telegram_group_provider: str = "google_gemini"
    telegram_session_path: Path | None = None

    # Provider-specific outbound profile. Defaults match the zero-network mock.
    # External providers require a separately reviewed profile and fail closed.
    outbound_provider_name: str = "mock"
    outbound_provider_tier: str = "local"
    outbound_provider_boundary: str = "local"
    outbound_application_use_case: str = "professional"
    outbound_application_use_case_confirmed: bool = False
    outbound_data_policy_reviewed: bool = False
    outbound_data_policy_url: str = ""
    outbound_data_policy_revision: str = ""
    outbound_data_policy_valid_until: date | None = None
    outbound_consumer_use_allowed: bool = False
    outbound_developer_eligibility_confirmed: bool = False
    outbound_audience_eligibility_confirmed: bool = False
    outbound_training_status: str = "unknown"
    outbound_human_review_status: str = "unknown"
    outbound_human_review_disclosed: bool = False
    outbound_retention_days: int | None = None
    outbound_retention_verified: bool = False
    outbound_max_retention_days: int = 0
    # Some providers disclose a limited retention purpose but no fixed number
    # of days. This mode requires explicit owner acceptance; it is not ZDR.
    outbound_retention_mode: str = "exact_days"
    outbound_retention_uncertainty_accepted: bool = False
    outbound_image_egress_enabled: bool = False
    outbound_allowed_classifications: str = "public"

    @model_validator(mode="after")
    def validate_pacing_range(self) -> Settings:
        if self.response_pacing_max_seconds < self.response_pacing_min_seconds:
            raise ValueError("RESPONSE_PACING_MAX_SECONDS must be >= RESPONSE_PACING_MIN_SECONDS")
        return self

    @model_validator(mode="after")
    def validate_group_provider_mode(self) -> Settings:
        if self.telegram_group_ai_enabled and self.telegram_group_local_validation:
            raise ValueError(
                "TELEGRAM_GROUP_AI_ENABLED and TELEGRAM_GROUP_LOCAL_VALIDATION cannot both be true"
            )
        if self.telegram_group_ai_enabled and self.telegram_group_provider != "google_gemini":
            raise ValueError(
                "TELEGRAM_GROUP_PROVIDER must be google_gemini when group AI is enabled"
            )
        if self.telegram_group_third_party_egress_enabled and not self.telegram_group_ai_enabled:
            raise ValueError(
                "TELEGRAM_GROUP_THIRD_PARTY_EGRESS_ENABLED requires TELEGRAM_GROUP_AI_ENABLED=true"
            )
        return self

    @model_validator(mode="after")
    def validate_guest_dm_provider_mode(self) -> Settings:
        if (
            self.telegram_guest_dm_third_party_egress_enabled
            and not self.telegram_guest_dm_ai_enabled
        ):
            raise ValueError(
                "TELEGRAM_GUEST_DM_THIRD_PARTY_EGRESS_ENABLED requires "
                "TELEGRAM_GUEST_DM_AI_ENABLED=true"
            )
        if self.telegram_guest_dm_ai_enabled and self.telegram_guest_dm_provider != "google_gemini":
            raise ValueError(
                "TELEGRAM_GUEST_DM_PROVIDER must be google_gemini when guest-DM AI is enabled"
            )
        return self

    @field_validator("telegram_guest_dm_provider")
    @classmethod
    def validate_telegram_guest_dm_provider(cls, value: str) -> str:
        value = value.strip().casefold()
        if value != "google_gemini":
            raise ValueError("TELEGRAM_GUEST_DM_PROVIDER currently supports only google_gemini")
        return value

    @field_validator("telegram_group_provider")
    @classmethod
    def validate_telegram_group_provider(cls, value: str) -> str:
        value = value.strip().casefold()
        if value != "google_gemini":
            raise ValueError("TELEGRAM_GROUP_PROVIDER currently supports only google_gemini")
        return value

    @field_validator("inference_provider")
    @classmethod
    def validate_inference_provider(cls, value: str) -> str:
        value = value.strip().casefold()
        if not re.fullmatch(r"[a-z][a-z0-9_-]{0,63}", value):
            raise ValueError("INFERENCE_PROVIDER must be a simple lowercase provider identifier")
        return value

    @field_validator("gemini_model")
    @classmethod
    def validate_model(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("GEMINI_MODEL must not be empty")
        return value

    @field_validator("gemini_temperature")
    @classmethod
    def validate_temperature(cls, value: float) -> float:
        if not 0 <= value <= 2:
            raise ValueError("GEMINI_TEMPERATURE must be between 0 and 2")
        return value

    @field_validator("gemini_max_output_tokens", "context_message_limit", "context_char_budget")
    @classmethod
    def validate_positive_limits(cls, value: int) -> int:
        if value <= 0:
            raise ValueError("Token, message, and context limits must be positive")
        return value

    @field_validator("quiet_hours_start", "quiet_hours_end")
    @classmethod
    def validate_quiet_hours_clock(cls, value: str) -> str:
        from datetime import time

        try:
            parsed = time.fromisoformat(value)
        except ValueError as exc:
            raise ValueError("Quiet-hours values must use HH:MM format") from exc
        if parsed.tzinfo is not None or len(value) != 5:
            raise ValueError("Quiet-hours values must use HH:MM format")
        return value

    @field_validator("response_pacing_min_seconds", "response_pacing_max_seconds")
    @classmethod
    def validate_response_pacing_bounds(cls, value: float) -> float:
        import math

        if not math.isfinite(value) or value < 0:
            raise ValueError("Response pacing bounds must be finite and non-negative")
        return value

    @field_validator("quiet_hours_timezone")
    @classmethod
    def validate_quiet_hours_timezone(cls, value: str) -> str:
        from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

        value = value.strip()
        if not value:
            raise ValueError("QUIET_HOURS_TIMEZONE must not be empty")
        try:
            ZoneInfo(value)
        except ZoneInfoNotFoundError as exc:
            # Asia/Kolkata is handled by a fixed-offset fallback in schedule.py
            # on Windows installations without the optional IANA tz database.
            if value != "Asia/Kolkata":
                raise ValueError(f"Unknown timezone: {value}") from exc
        return value

    @field_validator("outbound_provider_name", "outbound_provider_tier")
    @classmethod
    def validate_outbound_provider_labels(cls, value: str) -> str:
        value = value.strip()
        if not value or len(value) > 100:
            raise ValueError("Outbound provider name and tier must contain 1 to 100 characters")
        return value

    @field_validator("outbound_provider_boundary")
    @classmethod
    def validate_outbound_boundary(cls, value: str) -> str:
        value = value.strip().casefold()
        if value not in {"external", "local"}:
            raise ValueError("OUTBOUND_PROVIDER_BOUNDARY must be 'external' or 'local'")
        return value

    @field_validator("outbound_application_use_case")
    @classmethod
    def validate_outbound_use_case(cls, value: str) -> str:
        value = value.strip().casefold()
        if value not in {"consumer", "professional", "business"}:
            raise ValueError(
                "OUTBOUND_APPLICATION_USE_CASE must be consumer, professional, or business"
            )
        return value

    @field_validator("outbound_training_status")
    @classmethod
    def validate_outbound_training_status(cls, value: str) -> str:
        value = value.strip().casefold()
        if value not in {"not_used", "opt_out_verified", "may_be_used", "unknown"}:
            raise ValueError("Invalid OUTBOUND_TRAINING_STATUS")
        return value

    @field_validator("outbound_human_review_status")
    @classmethod
    def validate_outbound_human_review_status(cls, value: str) -> str:
        value = value.strip().casefold()
        if value not in {"not_possible", "possible", "unknown"}:
            raise ValueError("Invalid OUTBOUND_HUMAN_REVIEW_STATUS")
        return value

    @field_validator("outbound_data_policy_url")
    @classmethod
    def validate_outbound_policy_url(cls, value: str) -> str:
        value = value.strip()
        if value and not value.startswith("https://"):
            raise ValueError("OUTBOUND_DATA_POLICY_URL must use HTTPS")
        return value

    @field_validator("outbound_data_policy_revision")
    @classmethod
    def validate_outbound_policy_revision(cls, value: str) -> str:
        value = value.strip()
        if len(value) > 120:
            raise ValueError("OUTBOUND_DATA_POLICY_REVISION must be at most 120 characters")
        return value

    @field_validator("outbound_retention_days", "outbound_max_retention_days")
    @classmethod
    def validate_outbound_retention(cls, value: int | None) -> int | None:
        if value is not None and value < 0:
            raise ValueError("Outbound retention days cannot be negative")
        return value

    @field_validator("outbound_retention_mode")
    @classmethod
    def validate_outbound_retention_mode(cls, value: str) -> str:
        value = value.strip().casefold()
        if value not in {"exact_days", "limited_unspecified", "unknown"}:
            raise ValueError(
                "OUTBOUND_RETENTION_MODE must be exact_days, limited_unspecified, or unknown"
            )
        return value

    @field_validator("outbound_allowed_classifications")
    @classmethod
    def validate_outbound_classifications(cls, value: str) -> str:
        allowed = {"public", "personal", "third_party"}
        items = {item.strip().casefold() for item in value.split(",") if item.strip()}
        if not items or not items <= allowed:
            raise ValueError(
                "OUTBOUND_ALLOWED_CLASSIFICATIONS must be a comma-separated subset of "
                "public, personal, third_party"
            )
        return ",".join(sorted(items))

    def resolved_database_path(self) -> Path:
        path = self.database_path.expanduser()
        return path.resolve()

    def resolved_personality_path(self) -> Path:
        path = self.personality_path.expanduser()
        return path.resolve()

    def validate_gemini_runtime(self, api_key: str | None) -> None:
        """Legacy validation helper retained for callers migrating to the registry."""
        if not api_key or not api_key.strip():
            raise ValueError(
                "Gemini API key not found. Run 'uv run companion provider set-key google_gemini' "
                "or set GEMINI_API_KEY in your environment."
            )


def parse_id_list(value: str, *, allow_negative: bool = False) -> set[int]:
    """Parse IDs; Telegram group/supergroup chat IDs may be negative."""
    parsed: set[int] = set()
    for item in value.split(","):
        item = item.strip()
        if not item:
            continue
        number = int(item)
        if number == 0 or (number < 0 and not allow_negative):
            raise ValueError("Telegram ID is invalid for this list")
        parsed.add(number)
    return parsed
