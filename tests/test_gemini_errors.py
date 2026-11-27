from __future__ import annotations

from datetime import date, timedelta
from types import SimpleNamespace

import pytest
from google.genai import types

from app.config import Settings
from app.inference.base import ProviderRequestError
from app.inference.gemini import GeminiAdapter, GeminiProviderError, OutboundDataBlocked
from app.inference.gemini_probe_contract import (
    PROBE_MARKER,
    PROBE_MODEL_ID,
    PROBE_PROMPT,
    PROBE_SYSTEM_INSTRUCTION,
)
from app.inference.privacy import DataClassification, ProviderPrivacyProfile


class SyntheticAPIError(Exception):
    def __init__(self, code: int, message: str = "PRIVATE PROVIDER BODY MUST NOT LEAK") -> None:
        super().__init__(message)
        self.code = code


class FakeModels:
    def __init__(self, *, error: Exception | None = None, text: str = "Synthetic answer") -> None:
        self.error = error
        self.text = text
        self.calls = 0
        self.requests: list[dict[str, object]] = []

    async def generate_content(self, **kwargs: object) -> SimpleNamespace:
        self.calls += 1
        self.requests.append(kwargs)
        if self.error is not None:
            raise self.error
        return SimpleNamespace(text=self.text)


def _approved_test_profile() -> ProviderPrivacyProfile:
    return ProviderPrivacyProfile(
        provider_id="google_gemini",
        # The adapter's policy gate requires the Gemini Paid tier for PERSONAL
        # classification. This is a synthetic test profile paired with FakeModels;
        # it does not change or attest the real project's .env settings.
        account_tier="paid",
        boundary="external",
        application_use_case="professional",
        application_use_case_confirmed=True,
        policy_reviewed=True,
        policy_url="https://example.test/terms",
        policy_revision="synthetic-test-v1",
        valid_until=date.today() + timedelta(days=1),
        consumer_use_allowed=False,
        developer_eligibility_confirmed=True,
        audience_eligibility_confirmed=True,
        training_status="not_used",
        human_review_status="not_possible",
        human_review_disclosed=False,
        retention_days=0,
        retention_verified=True,
        max_retention_days=0,
        allowed_classifications=frozenset({DataClassification.PERSONAL}),
    )


def _adapter(models: FakeModels) -> GeminiAdapter:
    adapter = GeminiAdapter.__new__(GeminiAdapter)
    adapter.model = "gemini-3.1-flash-lite"
    adapter.temperature = 0.4
    adapter.privacy_profile = _approved_test_profile()
    adapter.client = SimpleNamespace(aio=SimpleNamespace(models=models))
    return adapter


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("status_code", "category", "message_fragment", "retry_later"),
    [
        (503, "service_unavailable", "temporarily unavailable", True),
        (408, "service_unavailable", "temporarily unavailable", True),
        (429, "quota_or_rate_limit", "quota or rate limit", True),
        (401, "authentication_or_permission", "project permission", False),
        (403, "authentication_or_permission", "project permission", False),
        (404, "request_rejected", "rejected this request", False),
    ],
)
async def test_generate_maps_http_failures_to_sanitized_errors(
    status_code: int,
    category: str,
    message_fragment: str,
    retry_later: bool,
) -> None:
    raw_message = "PRIVATE PROVIDER BODY MUST NOT LEAK"
    models = FakeModels(error=SyntheticAPIError(status_code, raw_message))
    adapter = _adapter(models)

    with pytest.raises(GeminiProviderError) as caught:
        await adapter.generate(
            system_instruction="Synthetic persona",
            transcript="Synthetic public prompt",
            max_output_tokens=100,
            data_classification=DataClassification.PERSONAL,
        )

    error = caught.value
    assert isinstance(error, ProviderRequestError)
    assert error.category == category
    assert error.status_code == status_code
    assert error.retry_later is retry_later
    assert message_fragment in error.user_message
    assert raw_message not in str(error)
    assert raw_message not in error.user_message
    assert models.calls == 1


@pytest.mark.asyncio
async def test_generate_maps_connection_failure_without_exposing_exception_text() -> None:
    models = FakeModels(error=TimeoutError("private host and request details"))
    adapter = _adapter(models)

    with pytest.raises(GeminiProviderError) as caught:
        await adapter.generate(
            system_instruction="Synthetic persona",
            transcript="Synthetic public prompt",
            max_output_tokens=100,
            data_classification=DataClassification.PERSONAL,
        )

    assert caught.value.category == "connection_error"
    assert caught.value.retry_later is True
    assert "private host" not in str(caught.value)
    assert models.calls == 1


@pytest.mark.asyncio
async def test_generate_reports_empty_response_as_sanitized_provider_error() -> None:
    adapter = _adapter(FakeModels(text="  "))

    with pytest.raises(GeminiProviderError, match="empty response") as caught:
        await adapter.generate(
            system_instruction="Synthetic persona",
            transcript="Synthetic public prompt",
            max_output_tokens=100,
            data_classification=DataClassification.PERSONAL,
        )

    assert caught.value.category == "empty_response"
    assert caught.value.status_code is None


def test_gemini_adapter_disables_hidden_sdk_retries(monkeypatch: pytest.MonkeyPatch) -> None:
    captured: dict[str, object] = {}

    def fake_client(**kwargs: object) -> object:
        captured.update(kwargs)
        return SimpleNamespace(aio=SimpleNamespace())

    from app.inference import gemini as gemini_module

    monkeypatch.setattr(gemini_module.genai, "Client", fake_client)
    adapter = GeminiAdapter(
        api_key="synthetic-api-key-that-is-long-enough",
        model="gemini-3.1-flash-lite",
        settings=Settings(_env_file=None),
    )

    options = captured["http_options"]
    assert isinstance(options, types.HttpOptions)
    assert options.retry_options is not None
    assert options.retry_options.attempts == 1
    assert adapter.model == "gemini-3.1-flash-lite"


@pytest.mark.asyncio
async def test_privacy_gate_still_blocks_before_gemini_request() -> None:
    models = FakeModels()
    adapter = _adapter(models)
    adapter.privacy_profile = ProviderPrivacyProfile(
        provider_id="google_gemini",
        account_tier="free",
        boundary="external",
        application_use_case="professional",
        application_use_case_confirmed=True,
        policy_reviewed=False,
        policy_url="",
        policy_revision="",
        valid_until=None,
        consumer_use_allowed=False,
        developer_eligibility_confirmed=False,
        audience_eligibility_confirmed=False,
        training_status="unknown",
        human_review_status="unknown",
        human_review_disclosed=False,
        retention_days=None,
        retention_verified=False,
        max_retention_days=0,
        allowed_classifications=frozenset({DataClassification.PUBLIC}),
    )

    with pytest.raises(OutboundDataBlocked):
        await adapter.generate(
            system_instruction="Synthetic persona",
            transcript="Synthetic public prompt",
            max_output_tokens=100,
            data_classification=DataClassification.PERSONAL,
        )

    assert models.calls == 0


def test_cli_uses_only_the_sanitized_provider_message() -> None:
    from app.cli import _provider_error_message

    error = GeminiProviderError(
        category="service_unavailable",
        status_code=503,
        retry_later=True,
        user_message="Google Gemini is temporarily unavailable (HTTP 503).",
    )
    assert _provider_error_message(error, "generic fallback") == (
        "Google Gemini is temporarily unavailable (HTTP 503)."
    )


def test_cli_uses_generic_fallback_for_unclassified_errors() -> None:
    from app.cli import _provider_error_message

    error = RuntimeError("raw provider body must not be displayed")
    assert _provider_error_message(error, "generic fallback") == "generic fallback"


@pytest.mark.asyncio
async def test_synthetic_adapter_method_uses_fixed_payload_without_opening_privacy_gate() -> None:
    models = FakeModels(text=f"Two sentence synthetic response. {PROBE_MARKER}")
    adapter = _adapter(models)
    blocked_profile = ProviderPrivacyProfile(
        provider_id="google_gemini",
        account_tier="free",
        boundary="external",
        application_use_case="professional",
        application_use_case_confirmed=True,
        policy_reviewed=False,
        policy_url="",
        policy_revision="",
        valid_until=None,
        consumer_use_allowed=False,
        developer_eligibility_confirmed=False,
        audience_eligibility_confirmed=False,
        training_status="unknown",
        human_review_status="unknown",
        human_review_disclosed=False,
        retention_days=None,
        retention_verified=False,
        max_retention_days=0,
        allowed_classifications=frozenset({DataClassification.PUBLIC}),
    )
    adapter.privacy_profile = blocked_profile

    reply = await adapter.generate_synthetic_probe()

    assert PROBE_MARKER in reply
    assert models.calls == 1
    request = models.requests[0]
    assert request["model"] == PROBE_MODEL_ID
    assert request["contents"] == PROBE_PROMPT
    config = request["config"]
    assert isinstance(config, types.GenerateContentConfig)
    assert config.system_instruction == PROBE_SYSTEM_INSTRUCTION
    assert config.temperature == 0.4
    assert config.max_output_tokens == 128
    assert adapter.privacy_profile is blocked_profile

    # The synthetic-only method is not a general egress bypass.
    with pytest.raises(OutboundDataBlocked):
        await adapter.generate(
            system_instruction="Synthetic persona",
            transcript="Owner-private conversation text",
            max_output_tokens=100,
            data_classification=DataClassification.PERSONAL,
        )
    assert models.calls == 1


@pytest.mark.asyncio
async def test_synthetic_adapter_method_rejects_other_models_before_transport() -> None:
    models = FakeModels()
    adapter = _adapter(models)
    adapter.model = "another-model"

    with pytest.raises(ValueError, match=PROBE_MODEL_ID):
        await adapter.generate_synthetic_probe()

    assert models.calls == 0


@pytest.mark.asyncio
async def test_synthetic_adapter_uses_sanitized_provider_error_mapping() -> None:
    raw_message = "PRIVATE PROVIDER BODY MUST NOT LEAK"
    adapter = _adapter(FakeModels(error=SyntheticAPIError(503, raw_message)))

    with pytest.raises(GeminiProviderError) as caught:
        await adapter.generate_synthetic_probe()

    assert caught.value.category == "service_unavailable"
    assert caught.value.status_code == 503
    assert raw_message not in str(caught.value)
