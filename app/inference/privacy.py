from __future__ import annotations

import re
from dataclasses import dataclass, replace
from datetime import date
from enum import StrEnum
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from app.config import Settings


class DataClassification(StrEnum):
    """Sensitivity of content about to cross the inference-provider boundary."""

    PUBLIC = "public"
    PERSONAL = "personal"
    THIRD_PARTY = "third_party"
    GUEST_DM_THIRD_PARTY = "guest_dm_third_party"
    GROUP_THIRD_PARTY = "group_third_party"
    SENSITIVE = "sensitive"
    UNKNOWN = "unknown"


_SENSITIVE_TEXT_PATTERNS = (
    re.compile(
        r"\b(?:password|passphrase|api\s*key|access\s*token|bearer\s+|private\s+key|"
        r"seed\s+phrase|recovery\s+(?:phrase|code)|one[- ]time\s+(?:password|code)|otp)\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\b(?:aadhaar|aadhar|pan\s+(?:card|number)|passport\s+number|"
        r"bank\s+account|account\s+number|cvv|upi\s+pin|credit\s+card)\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\b(?:my\s+diagnosis|medical\s+record|medical\s+report|"
        r"my\s+prescription|blood\s+test\s+result|mental\s+health\s+record)\b",
        re.IGNORECASE,
    ),
    re.compile(r"\bAIza[0-9A-Za-z_-]{20,}\b"),
    re.compile(r"\b(?:ghp_|gho_|github_pat_|xox[baprs]-)[0-9A-Za-z_-]{12,}\b"),
    re.compile(r"\bsk-[A-Za-z0-9_-]{16,}\b"),
)


def contains_sensitive_markers(text: str) -> bool:
    """Detect a limited set of high-risk markers in text supplied to a provider.

    This is a defence-in-depth heuristic, not complete data-loss prevention.
    """
    return any(pattern.search(text) for pattern in _SENSITIVE_TEXT_PATTERNS)


def classify_message_data(*, audience: str, text: str) -> DataClassification:
    """Apply a conservative heuristic before provider egress.

    This catches common credential/financial/identity/health markers, but it is
    not a complete DLP system. Unknown or unmatched owner content is still
    classified as personal, and callers must never treat this as a guarantee
    that secrets or sensitive facts have been detected.
    """
    if contains_sensitive_markers(text):
        return DataClassification.SENSITIVE
    if audience == "owner_private":
        return DataClassification.PERSONAL
    if audience == "guest_dm":
        return DataClassification.GUEST_DM_THIRD_PARTY
    if audience == "group":
        return DataClassification.GROUP_THIRD_PARTY
    return DataClassification.UNKNOWN


@dataclass(frozen=True)
class ProviderPrivacyProfile:
    """Owner-reviewed snapshot of the selected provider's current data terms.

    These values are explicit operator attestations, not facts fetched from the
    provider. A profile must be reviewed against the linked terms and refreshed
    before its expiry date. Unknown values intentionally fail closed.
    """

    provider_id: str
    account_tier: str
    boundary: str
    application_use_case: str
    application_use_case_confirmed: bool
    policy_reviewed: bool
    policy_url: str
    policy_revision: str
    valid_until: date | None
    consumer_use_allowed: bool
    developer_eligibility_confirmed: bool
    audience_eligibility_confirmed: bool
    training_status: str
    human_review_status: str
    human_review_disclosed: bool
    retention_days: int | None
    retention_verified: bool
    max_retention_days: int
    allowed_classifications: frozenset[DataClassification]
    retention_mode: str = "exact_days"
    retention_uncertainty_accepted: bool = False
    image_egress_enabled: bool = False


@dataclass(frozen=True)
class DataEgressDecision:
    allowed: bool
    reason: str
    provider_id: str
    classification: DataClassification


def _classification_set(raw: str) -> frozenset[DataClassification]:
    values: set[DataClassification] = set()
    for item in raw.split(","):
        value = item.strip().casefold()
        if not value:
            continue
        try:
            values.add(DataClassification(value))
        except ValueError as exc:
            raise ValueError(f"Unsupported outbound data classification: {value}") from exc
    return frozenset(values)


def provider_profile_from_settings(settings: Settings) -> ProviderPrivacyProfile:
    """Build the effective provider profile from validated application settings."""
    return ProviderPrivacyProfile(
        provider_id=settings.outbound_provider_name.strip().casefold(),
        account_tier=settings.outbound_provider_tier.strip(),
        boundary=settings.outbound_provider_boundary.strip().casefold(),
        application_use_case=settings.outbound_application_use_case.strip().casefold(),
        application_use_case_confirmed=settings.outbound_application_use_case_confirmed,
        policy_reviewed=settings.outbound_data_policy_reviewed,
        policy_url=settings.outbound_data_policy_url.strip(),
        policy_revision=settings.outbound_data_policy_revision.strip(),
        valid_until=settings.outbound_data_policy_valid_until,
        consumer_use_allowed=settings.outbound_consumer_use_allowed,
        developer_eligibility_confirmed=settings.outbound_developer_eligibility_confirmed,
        audience_eligibility_confirmed=settings.outbound_audience_eligibility_confirmed,
        training_status=settings.outbound_training_status.strip().casefold(),
        human_review_status=settings.outbound_human_review_status.strip().casefold(),
        human_review_disclosed=settings.outbound_human_review_disclosed,
        retention_days=settings.outbound_retention_days,
        retention_verified=settings.outbound_retention_verified,
        max_retention_days=settings.outbound_max_retention_days,
        allowed_classifications=_classification_set(settings.outbound_allowed_classifications),
        retention_mode=settings.outbound_retention_mode,
        retention_uncertainty_accepted=settings.outbound_retention_uncertainty_accepted,
        image_egress_enabled=settings.outbound_image_egress_enabled,
    )


def evaluate_data_egress(
    *,
    profile: ProviderPrivacyProfile,
    actual_provider_id: str,
    actual_provider_boundary: str,
    classification: DataClassification | str,
    third_party_context_consent: bool = False,
    today: date | None = None,
) -> DataEgressDecision:
    """Evaluate whether request content may leave Yue's machine.

    This checks provider eligibility and data handling separately from Telegram
    access/consent. Third-party content additionally needs a valid, exact-scope
    consent result from the Telegram consent layer.
    """
    try:
        selected_classification = DataClassification(classification)
    except ValueError:
        selected_classification = DataClassification.UNKNOWN

    expected_provider = profile.provider_id.strip().casefold()
    supplied_provider = str(actual_provider_id or "").strip().casefold()

    def deny(reason: str) -> DataEgressDecision:
        return DataEgressDecision(
            False,
            reason,
            expected_provider or "unknown",
            selected_classification,
        )

    if not expected_provider or not supplied_provider or expected_provider != supplied_provider:
        return deny("The configured provider does not match the active inference adapter.")
    supplied_boundary = str(actual_provider_boundary or "").strip().casefold()
    if supplied_boundary not in {"external", "local"} or supplied_boundary != profile.boundary:
        return deny("The configured data boundary does not match the active inference adapter.")
    if selected_classification is DataClassification.UNKNOWN:
        return deny("The content classification is unknown; outbound processing is blocked.")
    if not profile.account_tier.strip():
        return deny("The provider account tier has not been identified.")
    if (
        selected_classification
        in {
            DataClassification.THIRD_PARTY,
            DataClassification.GUEST_DM_THIRD_PARTY,
            DataClassification.GROUP_THIRD_PARTY,
        }
        and not third_party_context_consent
    ):
        return deny("Verified consent for every affected person in this exact context is missing.")
    if (
        expected_provider == "google_gemini"
        and selected_classification
        in {
            DataClassification.PERSONAL,
            DataClassification.THIRD_PARTY,
            DataClassification.GUEST_DM_THIRD_PARTY,
            DataClassification.GROUP_THIRD_PARTY,
        }
        and profile.account_tier.strip().casefold() != "paid"
    ):
        return deny(
            "Google Gemini personal or third-party egress requires a Paid-tier API project "
            "with an active Cloud Billing account."
        )

    # A genuinely local inference backend does not transfer prompts to a vendor.
    # The backend must identify itself and be explicitly configured as local.
    if profile.boundary == "local":
        return DataEgressDecision(
            True,
            "The selected inference backend is configured as local; no provider egress occurs.",
            expected_provider,
            selected_classification,
        )
    if profile.boundary != "external":
        return deny("The provider data boundary is unknown; outbound processing is blocked.")
    if profile.application_use_case not in {"consumer", "professional", "business"}:
        return deny(
            "The application's use case must be identified as consumer, professional, or business."
        )
    if not profile.application_use_case_confirmed:
        return deny(
            "Provider confirmation for the application's stated use case has not been recorded."
        )
    if selected_classification is DataClassification.SENSITIVE:
        return deny("Sensitive content is not sent to external providers by Yue's privacy policy.")

    if not profile.policy_reviewed:
        return deny("The selected provider's current terms have not been reviewed and approved.")
    if not profile.policy_url.startswith("https://") or not profile.policy_revision:
        return deny("The reviewed provider terms URL or revision is missing.")
    current_date = today or date.today()
    if profile.valid_until is None or profile.valid_until < current_date:
        return deny("The provider policy review is missing an expiry date or has expired.")
    if profile.application_use_case == "consumer" and not profile.consumer_use_allowed:
        return deny("The provider's terms have not been verified to allow this consumer use case.")
    if not profile.developer_eligibility_confirmed:
        return deny("Developer, account, age and regional eligibility have not been verified.")
    if not profile.audience_eligibility_confirmed:
        return deny(
            "The provider's intended-user and audience eligibility requirements "
            "have not been verified."
        )
    if profile.training_status not in {"not_used", "opt_out_verified"}:
        return deny("Training-use status is unknown or has not been verified as disabled.")
    if profile.human_review_status not in {"not_possible", "possible"}:
        return deny("Human-review handling is unknown under the reviewed provider terms.")
    if profile.human_review_status == "possible" and not profile.human_review_disclosed:
        return deny("Potential human review has not been disclosed to the affected user.")
    if profile.retention_mode == "exact_days":
        if not profile.retention_verified or profile.retention_days is None:
            return deny("Provider content-retention duration has not been verified.")
        if profile.retention_days < 0 or profile.retention_days > profile.max_retention_days:
            return deny("Provider retention exceeds the configured maximum accepted retention.")
    elif profile.retention_mode == "limited_unspecified":
        if not profile.retention_verified:
            return deny("The provider's limited-period retention terms have not been reviewed.")
        if not profile.retention_uncertainty_accepted:
            return deny(
                "The provider does not publish an exact retention duration; owner acceptance "
                "of this uncertainty has not been recorded."
            )
        if profile.retention_days is not None:
            return deny(
                "Do not assign a fabricated exact retention duration to a limited-unspecified "
                "provider policy."
            )
    else:
        return deny(
            "Provider content-retention handling is unknown; outbound processing is blocked."
        )
    if selected_classification not in profile.allowed_classifications:
        return deny(f"The provider profile does not permit {selected_classification.value} data.")
    return DataEgressDecision(
        True,
        "Provider eligibility, retention, training, review and data-classification checks passed.",
        expected_provider,
        selected_classification,
    )


def evaluate_group_third_party_egress(
    settings: Settings,
    *,
    actual_provider_id: str,
    actual_provider_boundary: str,
    third_party_context_consent: bool,
    profile: ProviderPrivacyProfile | None = None,
    today: date | None = None,
) -> DataEgressDecision:
    """Evaluate the separately controlled group-only third-party egress route.

    This narrowly adds GROUP_THIRD_PARTY to a copy of the reviewed provider profile only
    for Telegram group inference. The global profile used by owner-private and
    guest-DM paths is never mutated or widened. Callers must supply the result of
    the exact-scope group-consent checks; this function does not create consent.
    """
    provider_id = str(actual_provider_id or "").strip().casefold()
    boundary = str(actual_provider_boundary or "").strip().casefold()

    def deny(reason: str) -> DataEgressDecision:
        return DataEgressDecision(
            False,
            reason,
            provider_id or "unknown",
            DataClassification.GROUP_THIRD_PARTY,
        )

    if not settings.telegram_group_ai_enabled:
        return deny("Telegram group AI is disabled; no group content was sent externally.")
    if not settings.telegram_group_third_party_egress_enabled:
        return deny(
            "The separate group-only third-party egress switch is disabled; "
            "no group content was sent externally."
        )
    if boundary != "external":
        return deny("Group third-party egress requires a reviewed external provider profile.")

    base_profile = profile or provider_profile_from_settings(settings)
    group_profile = replace(
        base_profile,
        allowed_classifications=(
            base_profile.allowed_classifications | {DataClassification.GROUP_THIRD_PARTY}
        ),
    )
    return evaluate_data_egress(
        profile=group_profile,
        actual_provider_id=provider_id,
        actual_provider_boundary=boundary,
        classification=DataClassification.GROUP_THIRD_PARTY,
        third_party_context_consent=third_party_context_consent,
        today=today,
    )


def evaluate_guest_dm_third_party_egress(
    settings: Settings,
    *,
    actual_provider_id: str,
    actual_provider_boundary: str,
    third_party_context_consent: bool,
    profile: ProviderPrivacyProfile | None = None,
    today: date | None = None,
) -> DataEgressDecision:
    """Evaluate the separately controlled guest-private-DM egress route.

    This narrowly adds GUEST_DM_THIRD_PARTY to a copy of the reviewed provider profile only
    for owner-allowlisted guest DMs. The global profile used by owner-private chats
    and group traffic is never mutated or widened. Callers must supply the result
    of the exact guest-DM local-storage and provider-consent checks.
    """
    provider_id = str(actual_provider_id or "").strip().casefold()
    boundary = str(actual_provider_boundary or "").strip().casefold()

    def deny(reason: str) -> DataEgressDecision:
        return DataEgressDecision(
            False,
            reason,
            provider_id or "unknown",
            DataClassification.GUEST_DM_THIRD_PARTY,
        )

    if not settings.telegram_guest_dm_ai_enabled:
        return deny("Telegram guest-DM AI is disabled; no guest content was sent externally.")
    if not settings.telegram_guest_dm_third_party_egress_enabled:
        return deny(
            "The separate guest-DM third-party egress switch is disabled; "
            "no guest content was sent externally."
        )
    if boundary != "external":
        return deny("Guest-DM third-party egress requires a reviewed external provider profile.")

    base_profile = profile or provider_profile_from_settings(settings)
    guest_profile = replace(
        base_profile,
        allowed_classifications=base_profile.allowed_classifications
        | {DataClassification.GUEST_DM_THIRD_PARTY},
    )
    return evaluate_data_egress(
        profile=guest_profile,
        actual_provider_id=provider_id,
        actual_provider_boundary=boundary,
        classification=DataClassification.GUEST_DM_THIRD_PARTY,
        third_party_context_consent=third_party_context_consent,
        today=today,
    )


def format_privacy_status(
    settings: Settings, *, actual_provider_id: str, actual_provider_boundary: str
) -> str:
    """Return a safe, classification-specific status without making a network request."""
    profile = provider_profile_from_settings(settings)
    checks = (
        ("Public-content egress", DataClassification.PUBLIC, False),
        ("Personal-data egress", DataClassification.PERSONAL, False),
        ("Third-party egress (assuming exact consent)", DataClassification.THIRD_PARTY, True),
        ("Sensitive-content egress", DataClassification.SENSITIVE, False),
    )
    results: list[str] = []
    for label, classification, consent in checks:
        decision = evaluate_data_egress(
            profile=profile,
            actual_provider_id=actual_provider_id,
            actual_provider_boundary=actual_provider_boundary,
            classification=classification,
            third_party_context_consent=consent,
        )
        status = "AVAILABLE" if decision.allowed else "BLOCKED"
        results.append(f"{label}: {status} — {decision.reason}")

    boundary_label = "local" if profile.boundary == "local" else "external"
    if profile.retention_mode == "limited_unspecified":
        if profile.retention_verified and profile.retention_uncertainty_accepted:
            retention_status = (
                "limited period; exact duration not published (reviewed and accepted; NOT ZDR)"
            )
        elif profile.retention_verified:
            retention_status = (
                "limited period; exact duration not published (owner acceptance missing)"
            )
        else:
            retention_status = "not verified"
    elif profile.retention_mode == "exact_days" and profile.retention_verified:
        retention_status = f"{profile.retention_days} day(s) (verified)"
    else:
        retention_status = "unknown"
    if profile.training_status == "not_used":
        training_status = "not used to improve provider products (reviewed terms)"
    elif profile.training_status == "opt_out_verified":
        training_status = "provider opt-out verified"
    elif profile.training_status == "may_be_used":
        training_status = "may be used to improve provider products"
    else:
        training_status = "unknown"
    return "\n".join(
        (
            "Provider privacy status",
            f"Provider: {profile.provider_id or 'not configured'} "
            f"({profile.account_tier or 'unknown tier'})",
            f"Data boundary: {boundary_label}",
            f"Prompt/response training: {training_status}",
            f"Prompt/response retention: {retention_status}",
            f"Human-review handling: {profile.human_review_status} "
            f"({'disclosed' if profile.human_review_disclosed else 'not disclosed'})",
            f"Image egress: {'ENABLED' if profile.image_egress_enabled else 'DISABLED'}",
            *results,
            "Telegram processing: separately controlled by the Telegram policy and consent gates",
        )
    )
