from __future__ import annotations

from collections.abc import Sequence

from google import genai
from google.genai import types

from app.config import Settings
from app.inference.base import ProviderRequestError
from app.inference.gemini_probe_contract import (
    PROBE_MODEL_ID,
    PROBE_PROMPT,
    PROBE_SYSTEM_INSTRUCTION,
)
from app.inference.image_input import LocalImage
from app.inference.privacy import (
    DataClassification,
    ProviderPrivacyProfile,
    classify_message_data,
    contains_sensitive_markers,
    evaluate_data_egress,
    evaluate_group_third_party_egress,
    evaluate_guest_dm_third_party_egress,
    provider_profile_from_settings,
)


class OutboundDataBlocked(RuntimeError):
    """Raised before provider transport when privacy policy denies data egress."""


class GeminiProviderError(ProviderRequestError):
    """Sanitized Gemini failure safe to show to the local operator.

    The original SDK exception is retained only as ``__cause__`` for debugging.
    Its message/body is deliberately excluded from this exception's public text.
    """

    def __init__(
        self,
        *,
        category: str,
        user_message: str,
        status_code: int | None = None,
        retry_later: bool = False,
    ) -> None:
        self.category = category
        self.status_code = status_code
        self.retry_later = retry_later
        super().__init__(user_message)


def _gemini_http_status(exc: Exception) -> int | None:
    """Read only a validated HTTP status from a Google SDK exception."""
    for attribute in ("code", "status_code"):
        value = getattr(exc, attribute, None)
        if type(value) is int and 100 <= value <= 599:
            return value
    return None


def _classify_gemini_failure(exc: Exception) -> GeminiProviderError:
    """Convert SDK/network exceptions to actionable, content-free diagnostics."""
    status = _gemini_http_status(exc)
    status_suffix = f" (HTTP {status})" if status is not None else ""
    if status == 429:
        return GeminiProviderError(
            category="quota_or_rate_limit",
            status_code=status,
            retry_later=True,
            user_message=(
                "Google Gemini reported a quota or rate limit"
                f"{status_suffix}. Check the selected AI Studio project's usage and limits. "
                "No automatic retry was made."
            ),
        )
    if status in {401, 403}:
        return GeminiProviderError(
            category="authentication_or_permission",
            status_code=status,
            user_message=(
                "Google rejected Gemini authentication or project permission"
                f"{status_suffix}. Check the API key's project and API access restrictions. "
                "The key was not exposed."
            ),
        )
    if status is not None and (status == 408 or 500 <= status <= 599):
        return GeminiProviderError(
            category="service_unavailable",
            status_code=status,
            retry_later=True,
            user_message=(
                f"Google Gemini is temporarily unavailable{status_suffix}. "
                "No automatic retry was made; try again later."
            ),
        )
    if status is not None and 400 <= status < 500:
        return GeminiProviderError(
            category="request_rejected",
            status_code=status,
            user_message=(
                f"Google Gemini rejected this request{status_suffix}. Check model availability "
                "and request compatibility. No automatic retry was made."
            ),
        )
    if isinstance(exc, (TimeoutError, ConnectionError, OSError)):
        return GeminiProviderError(
            category="connection_error",
            retry_later=True,
            user_message=(
                "Yue could not reach Google Gemini because the connection timed out or failed. "
                "Check your internet connection and Google AI Studio status. "
                "No automatic retry was made."
            ),
        )
    return GeminiProviderError(
        category="unknown_provider_error",
        status_code=status,
        user_message=(
            "The Gemini request failed for an unexpected reason. Check Google AI Studio status "
            "and the selected project's diagnostics. Provider error details were withheld."
        ),
    )


class GeminiAdapter:
    """Gemini Developer API adapter guarded by Yue's provider privacy policy."""

    provider_id = "google_gemini"
    display_name = "Google Gemini Developer API"
    data_boundary = "external"
    supports_images = True

    def __init__(
        self,
        *,
        api_key: str,
        model: str,
        temperature: float = 0.9,
        settings: Settings | None = None,
    ) -> None:
        self.model = model
        self.temperature = temperature
        self.settings = settings or Settings()
        self.privacy_profile = provider_profile_from_settings(self.settings)
        # One explicit request per user action. Do not let the SDK silently
        # repeat quota-consuming calls; callers receive a safe, classified error.
        self.client = genai.Client(
            api_key=api_key,
            http_options=types.HttpOptions(
                retry_options=types.HttpRetryOptions(attempts=1),
            ),
        )

    def set_privacy_profile(self, profile: ProviderPrivacyProfile) -> None:
        """Synchronize the adapter guard with the application-owned settings."""
        self.privacy_profile = profile

    def _require_egress(
        self,
        *,
        classification: DataClassification,
        evidence_text: str = "",
        third_party_context_consent: bool = False,
    ) -> None:
        if contains_sensitive_markers(evidence_text):
            classification = DataClassification.SENSITIVE
        if classification is DataClassification.GROUP_THIRD_PARTY:
            decision = evaluate_group_third_party_egress(
                self.settings,
                actual_provider_id=self.provider_id,
                actual_provider_boundary=self.data_boundary,
                third_party_context_consent=third_party_context_consent,
                profile=self.privacy_profile,
            )
        elif classification is DataClassification.GUEST_DM_THIRD_PARTY:
            decision = evaluate_guest_dm_third_party_egress(
                self.settings,
                actual_provider_id=self.provider_id,
                actual_provider_boundary=self.data_boundary,
                third_party_context_consent=third_party_context_consent,
                profile=self.privacy_profile,
            )
        else:
            decision = evaluate_data_egress(
                profile=self.privacy_profile,
                actual_provider_id=self.provider_id,
                actual_provider_boundary=self.data_boundary,
                classification=classification,
                third_party_context_consent=third_party_context_consent,
            )
        if not decision.allowed:
            raise OutboundDataBlocked(decision.reason)

    async def _request_content(self, **kwargs: object) -> object:
        try:
            return await self.client.aio.models.generate_content(**kwargs)
        except GeminiProviderError:
            raise
        except Exception as exc:
            raise _classify_gemini_failure(exc) from exc

    @staticmethod
    def _response_text(response: object, *, empty_message: str) -> str:
        """Normalize a Gemini text response without exposing provider internals."""
        value = getattr(response, "text", None)
        text = value.strip() if isinstance(value, str) else ""
        if not text:
            raise GeminiProviderError(
                category="empty_response",
                user_message=empty_message,
            )
        return text

    async def generate_synthetic_probe(self) -> str:
        """Send the one compile-time fixed synthetic probe, never caller content.

        This intentionally does not use the normal data-egress gate because its
        payload is fixed, artificial, and contains no conversation data. The
        method takes no arguments, does not change ``privacy_profile``, and is
        not a general-purpose bypass for ``generate`` or image analysis.
        """
        if self.model != PROBE_MODEL_ID:
            raise ValueError(f"The synthetic Gemini probe is restricted to {PROBE_MODEL_ID}.")
        response = await self._request_content(
            model=PROBE_MODEL_ID,
            contents=PROBE_PROMPT,
            config=types.GenerateContentConfig(
                system_instruction=PROBE_SYSTEM_INSTRUCTION,
                temperature=0.4,
                max_output_tokens=128,
            ),
        )
        return self._response_text(
            response,
            empty_message=(
                "Google Gemini returned an empty synthetic probe response. No response was saved."
            ),
        )

    async def generate(
        self,
        *,
        system_instruction: str,
        transcript: str,
        max_output_tokens: int,
        data_classification: DataClassification = DataClassification.UNKNOWN,
        third_party_context_consent: bool = False,
    ) -> str:
        self._require_egress(
            classification=data_classification,
            evidence_text=transcript,
            third_party_context_consent=third_party_context_consent,
        )
        response = await self._request_content(
            model=self.model,
            contents=transcript,
            config=types.GenerateContentConfig(
                system_instruction=system_instruction,
                temperature=self.temperature,
                max_output_tokens=max_output_tokens,
            ),
        )
        return self._response_text(
            response,
            empty_message=(
                "Google Gemini returned an empty response. No assistant reply was saved."
            ),
        )

    async def generate_with_images(
        self,
        *,
        system_instruction: str,
        prompt: str,
        images: Sequence[LocalImage],
        max_output_tokens: int,
    ) -> str:
        """Analyze explicitly selected images only after the separate image gate passes."""
        if not images:
            raise ValueError("At least one image is required")
        if not self.privacy_profile.image_egress_enabled:
            return (
                "Image analysis is disabled by Yue's current provider policy. "
                "No image bytes or question were sent to an external provider."
            )
        classification = classify_message_data(audience="owner_private", text=prompt)
        if contains_sensitive_markers(prompt):
            classification = DataClassification.SENSITIVE
        decision = evaluate_data_egress(
            profile=self.privacy_profile,
            actual_provider_id=self.provider_id,
            actual_provider_boundary=self.data_boundary,
            classification=classification,
        )
        if not decision.allowed:
            return (
                "Image analysis was blocked by Yue's privacy gate. No image bytes or question "
                "were sent to an external provider. " + decision.reason
            )

        parts: list[types.Part] = [types.Part.from_text(text=prompt)]
        for index, image in enumerate(images, start=1):
            parts.append(types.Part.from_text(text=f"Image {index}:"))
            parts.append(types.Part.from_bytes(data=image.data, mime_type=image.mime_type))

        image_instruction = (
            system_instruction
            + "\n\nImage-input rules: analyze only the image bytes explicitly supplied "
            "for this request. Describe visible content accurately, distinguish observation "
            "from guesswork, do not claim access to other local files or metadata, do not "
            "identify real people, and do not infer sensitive personal traits."
        )
        response = await self._request_content(
            model=self.model,
            contents=parts,
            config=types.GenerateContentConfig(
                system_instruction=image_instruction,
                temperature=self.temperature,
                max_output_tokens=max_output_tokens,
            ),
        )
        return self._response_text(
            response,
            empty_message=(
                "Google Gemini returned an empty image-analysis response. No analysis was saved."
            ),
        )

    async def close(self) -> None:
        close = getattr(self.client.aio, "aclose", None)
        if close is not None:
            result = close()
            if hasattr(result, "__await__"):
                await result
