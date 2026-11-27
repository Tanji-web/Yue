from __future__ import annotations

import json
from datetime import date, timedelta
from email.message import Message
from io import BytesIO
from urllib.error import HTTPError

import pytest

from app.config import Settings
from app.inference.base import ProviderRequestError
from app.inference.openrouter import (
    OPENROUTER_FREE_MODEL,
    OpenRouterAdapter,
    OpenRouterEgressBlocked,
    OpenRouterError,
)
from app.inference.privacy import DataClassification


def _approved_settings(**overrides) -> Settings:
    values = {
        "_env_file": None,
        "inference_provider": "openrouter",
        "outbound_provider_name": "openrouter",
        "outbound_provider_tier": "free",
        "outbound_provider_boundary": "external",
        "outbound_application_use_case": "consumer",
        "outbound_application_use_case_confirmed": True,
        "outbound_data_policy_reviewed": True,
        "outbound_data_policy_url": "https://openrouter.ai/privacy",
        "outbound_data_policy_revision": "synthetic-test-review",
        "outbound_data_policy_valid_until": date.today() + timedelta(days=30),
        "outbound_consumer_use_allowed": True,
        "outbound_developer_eligibility_confirmed": True,
        "outbound_audience_eligibility_confirmed": True,
        "outbound_training_status": "opt_out_verified",
        "outbound_human_review_status": "possible",
        "outbound_human_review_disclosed": True,
        "outbound_retention_days": 0,
        "outbound_retention_verified": True,
        "outbound_max_retention_days": 0,
        "outbound_allowed_classifications": "public",
    }
    values.update(overrides)
    return Settings(**values)


class _FakeResponse:
    def __init__(self, value: dict) -> None:
        self._body = json.dumps(value).encode("utf-8")

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, traceback):
        del exc_type, exc, traceback
        return False

    def read(self, size: int = -1) -> bytes:
        return self._body[:size]


class _FakeOpener:
    def __init__(self, response: dict | None = None, error: Exception | None = None) -> None:
        self.response = response or {
            "choices": [{"message": {"content": "YUE_OPENROUTER_TEST_OK"}}]
        }
        self.error = error
        self.calls = 0
        self.request = None
        self.timeout = None

    def open(self, request, timeout: float):
        self.calls += 1
        self.request = request
        self.timeout = timeout
        if self.error:
            raise self.error
        return _FakeResponse(self.response)


async def test_openrouter_request_enforces_zero_cost_and_privacy_routing() -> None:
    opener = _FakeOpener()
    adapter = OpenRouterAdapter(
        api_key="synthetic-openrouter-key-long-enough-123",
        settings=_approved_settings(),
        opener=opener,
    )

    response = await adapter.generate(
        system_instruction="Synthetic system instruction",
        transcript="Synthetic public connectivity test",
        max_output_tokens=500,
        data_classification=DataClassification.PUBLIC,
    )

    assert response == "YUE_OPENROUTER_TEST_OK"
    assert opener.calls == 1
    assert opener.request.full_url == "https://openrouter.ai/api/v1/chat/completions"
    assert opener.request.get_header("Authorization") == (
        "Bearer synthetic-openrouter-key-long-enough-123"
    )
    payload = json.loads(opener.request.data)
    assert payload["model"] == OPENROUTER_FREE_MODEL
    assert payload["model"].endswith(":free")
    assert payload["max_tokens"] == 500
    assert payload["provider"] == {
        "zdr": True,
        "data_collection": "deny",
        "allow_fallbacks": False,
        "require_parameters": True,
        "max_price": {"prompt": 0, "completion": 0},
    }


async def test_openrouter_caps_output_tokens() -> None:
    opener = _FakeOpener()
    adapter = OpenRouterAdapter(
        api_key="synthetic-openrouter-key-long-enough-123",
        settings=_approved_settings(),
        opener=opener,
    )
    await adapter.generate(
        system_instruction="Synthetic system instruction",
        transcript="Synthetic public test",
        max_output_tokens=99_999,
        data_classification=DataClassification.PUBLIC,
    )
    payload = json.loads(opener.request.data)
    assert payload["max_tokens"] == 2_048


async def test_openrouter_blocks_personal_data_when_profile_only_allows_public() -> None:
    opener = _FakeOpener()
    adapter = OpenRouterAdapter(
        api_key="synthetic-openrouter-key-long-enough-123",
        settings=_approved_settings(),
        opener=opener,
    )
    with pytest.raises(OpenRouterEgressBlocked, match="does not permit personal"):
        await adapter.generate(
            system_instruction="Synthetic system instruction",
            transcript="Synthetic test",
            max_output_tokens=24,
            data_classification=DataClassification.PERSONAL,
        )
    assert opener.calls == 0


async def test_openrouter_blocks_recognizable_secret_even_when_marked_public() -> None:
    opener = _FakeOpener()
    adapter = OpenRouterAdapter(
        api_key="synthetic-openrouter-key-long-enough-123",
        settings=_approved_settings(outbound_allowed_classifications="public,personal,third_party"),
        opener=opener,
    )
    with pytest.raises(OpenRouterEgressBlocked, match="Sensitive content"):
        await adapter.generate(
            system_instruction="Synthetic system instruction",
            transcript="Synthetic sample: API key sk-abcdefghijklmnop123456",
            max_output_tokens=24,
            data_classification=DataClassification.PUBLIC,
        )
    assert opener.calls == 0


async def test_openrouter_requires_eligible_consumer_policy_profile() -> None:
    opener = _FakeOpener()
    adapter = OpenRouterAdapter(
        api_key="synthetic-openrouter-key-long-enough-123",
        settings=_approved_settings(outbound_data_policy_reviewed=False),
        opener=opener,
    )
    with pytest.raises(OpenRouterEgressBlocked, match="not been reviewed"):
        await adapter.generate(
            system_instruction="Synthetic system instruction",
            transcript="Synthetic public test",
            max_output_tokens=24,
            data_classification=DataClassification.PUBLIC,
        )
    assert opener.calls == 0


def test_adapter_does_not_allow_non_free_model_ids() -> None:
    assert OPENROUTER_FREE_MODEL.endswith(":free")
    # The adapter has no constructor argument or settings override for model ID.
    assert OpenRouterAdapter.model == OPENROUTER_FREE_MODEL


async def test_openrouter_http_error_does_not_retry_or_leak_body() -> None:
    headers = Message()
    headers.add_header("Content-Type", "application/json")
    http_error = HTTPError(
        "https://openrouter.ai/api/v1/chat/completions",
        429,
        "rate limited",
        headers,
        BytesIO(b'{"error":"synthetic prompt must not be exposed"}'),
    )
    opener = _FakeOpener(error=http_error)
    adapter = OpenRouterAdapter(
        api_key="synthetic-openrouter-key-long-enough-123",
        settings=_approved_settings(),
        opener=opener,
    )
    with pytest.raises(OpenRouterError, match="HTTP 429") as exc:
        await adapter.generate(
            system_instruction="Synthetic system instruction",
            transcript="Synthetic public test",
            max_output_tokens=24,
            data_classification=DataClassification.PUBLIC,
        )
    assert opener.calls == 1
    assert isinstance(exc.value, ProviderRequestError)
    assert "synthetic prompt" not in str(exc.value)
    assert "no retry" in str(exc.value)


async def test_openrouter_rejects_empty_content() -> None:
    opener = _FakeOpener(response={"choices": [{"message": {"content": " "}}]})
    adapter = OpenRouterAdapter(
        api_key="synthetic-openrouter-key-long-enough-123",
        settings=_approved_settings(),
        opener=opener,
    )
    with pytest.raises(OpenRouterError, match="empty"):
        await adapter.generate(
            system_instruction="Synthetic system instruction",
            transcript="Synthetic public test",
            max_output_tokens=24,
            data_classification=DataClassification.PUBLIC,
        )
