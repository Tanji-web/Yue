from __future__ import annotations

import asyncio
import json
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.request import HTTPRedirectHandler, Request, build_opener

from app.config import Settings
from app.inference.base import ProviderRequestError
from app.inference.privacy import (
    DataClassification,
    ProviderPrivacyProfile,
    contains_sensitive_markers,
    evaluate_data_egress,
    provider_profile_from_settings,
)

OPENROUTER_FREE_MODEL = "google/gemma-4-26b-a4b-it:free"
OPENROUTER_CHAT_COMPLETIONS_URL = "https://openrouter.ai/api/v1/chat/completions"
MAX_RESPONSE_BYTES = 5_000_000
MAX_OUTPUT_TOKENS = 2_048


class OpenRouterError(ProviderRequestError):
    """A sanitized OpenRouter transport or response error."""


class OpenRouterEgressBlocked(OpenRouterError):
    """Raised when Yue's local privacy policy denies an OpenRouter request."""


class _NoRedirectHandler(HTTPRedirectHandler):
    """Do not forward an Authorization header through an HTTP redirect."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: ANN001
        del req, fp, code, msg, headers, newurl
        return None


class OpenRouterAdapter:
    """OpenRouter adapter restricted to a zero-priced model and privacy-filtered routes.

    The adapter intentionally has no retry loop, model fallback, image input,
    tools, streaming, or dynamic paid-model selection. The request requires
    ZDR endpoints, providers that do not collect data, parameter support, no
    provider fallback, and a zero maximum token price.
    """

    provider_id = "openrouter"
    display_name = "OpenRouter (free, privacy-filtered)"
    data_boundary = "external"
    supports_images = False
    model = OPENROUTER_FREE_MODEL

    def __init__(
        self,
        *,
        api_key: str,
        settings: Settings,
        temperature: float = 0.7,
        timeout_seconds: float = 60.0,
        opener: Any | None = None,
    ) -> None:
        cleaned_key = api_key.strip()
        if len(cleaned_key) < 20:
            raise ValueError("OpenRouter API key is missing or invalid")
        if not 0 <= temperature <= 2:
            raise ValueError("OpenRouter temperature must be between 0 and 2")
        if not 1 <= timeout_seconds <= 120:
            raise ValueError("OpenRouter timeout must be between 1 and 120 seconds")

        # Keep this adapter pinned to an explicitly free model. Do not allow
        # settings, environment variables, or CLI input to select paid models.
        if not self.model.endswith(":free"):
            raise ValueError("OpenRouter adapter must use a :free model variant")

        self._api_key = cleaned_key
        self.temperature = temperature
        self.timeout_seconds = timeout_seconds
        self.privacy_profile = provider_profile_from_settings(settings)
        self._opener = opener or build_opener(_NoRedirectHandler())

    def set_privacy_profile(self, profile: ProviderPrivacyProfile) -> None:
        """Use the same reviewed profile snapshot as ConversationService."""
        self.privacy_profile = profile

    def _require_egress(
        self,
        *,
        classification: DataClassification,
        transcript: str,
        third_party_context_consent: bool,
    ) -> None:
        if contains_sensitive_markers(transcript):
            classification = DataClassification.SENSITIVE
        decision = evaluate_data_egress(
            profile=self.privacy_profile,
            actual_provider_id=self.provider_id,
            actual_provider_boundary=self.data_boundary,
            classification=classification,
            third_party_context_consent=third_party_context_consent,
        )
        if not decision.allowed:
            raise OpenRouterEgressBlocked(decision.reason)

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
            transcript=transcript,
            third_party_context_consent=third_party_context_consent,
        )
        if max_output_tokens <= 0:
            raise ValueError("max_output_tokens must be positive")

        payload = {
            "model": self.model,
            "messages": [
                {"role": "system", "content": system_instruction},
                {"role": "user", "content": transcript},
            ],
            "temperature": self.temperature,
            "max_tokens": min(max_output_tokens, MAX_OUTPUT_TOKENS),
            "stream": False,
            "provider": {
                "zdr": True,
                "data_collection": "deny",
                "allow_fallbacks": False,
                "require_parameters": True,
                "max_price": {"prompt": 0, "completion": 0},
            },
        }
        response = await asyncio.to_thread(self._post_json, payload)
        if not isinstance(response, dict):
            raise OpenRouterError("OpenRouter returned an invalid response object")

        choices = response.get("choices")
        if not isinstance(choices, list) or not choices:
            raise OpenRouterError("OpenRouter returned no completion choices")
        first_choice = choices[0]
        message = first_choice.get("message") if isinstance(first_choice, dict) else None
        content = message.get("content") if isinstance(message, dict) else None
        if not isinstance(content, str) or not content.strip():
            raise OpenRouterError("OpenRouter returned an empty or unsupported text response")
        return content.strip()

    def _post_json(self, payload: dict[str, Any]) -> dict[str, Any]:
        request = Request(
            OPENROUTER_CHAT_COMPLETIONS_URL,
            data=json.dumps(payload, separators=(",", ":")).encode("utf-8"),
            headers={
                "Authorization": f"Bearer {self._api_key}",
                "Content-Type": "application/json",
                "Accept": "application/json",
                "X-OpenRouter-Title": "Yue Local Companion",
                "User-Agent": "YueLocalCompanion/1.5.1",
            },
            method="POST",
        )
        try:
            with self._opener.open(request, timeout=self.timeout_seconds) as response:
                raw = response.read(MAX_RESPONSE_BYTES + 1)
        except HTTPError as exc:
            # Never include the response body: it may echo request details.
            raise OpenRouterError(
                f"OpenRouter returned HTTP {exc.code}; no retry or provider fallback was attempted."
            ) from None
        except (URLError, TimeoutError, OSError) as exc:
            # Expose the exception type only; URLs and transport detail are not
            # useful to the end user and can occasionally contain sensitive data.
            raise OpenRouterError(
                f"OpenRouter connection failed ({type(exc).__name__}); no retry was attempted."
            ) from None

        if len(raw) > MAX_RESPONSE_BYTES:
            raise OpenRouterError("OpenRouter response exceeded the 5 MB safety limit")
        try:
            decoded = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            raise OpenRouterError("OpenRouter returned invalid JSON") from None
        if not isinstance(decoded, dict):
            raise OpenRouterError("OpenRouter returned an invalid response object")
        if decoded.get("error"):
            error = decoded["error"]
            if isinstance(error, dict):
                code = error.get("code")
                # Do not echo provider error messages because they can contain
                # request information. A numeric code is safe to display.
                suffix = f" (code {code})" if isinstance(code, int) else ""
            else:
                suffix = ""
            raise OpenRouterError(
                "OpenRouter rejected the request" + suffix + "; no fallback was attempted."
            )
        return decoded

    async def close(self) -> None:
        # urllib's opener has no persistent session that needs closing.
        return None
