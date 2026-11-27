from __future__ import annotations

from datetime import date

import pytest

from app.config import Settings
from app.inference.gemini_probe import (
    PROBE_MARKER,
    PROBE_MODEL_ID,
    GeminiProbeError,
    _safe_failure_hint,
    _safe_http_status,
    run_synthetic_probe,
)
from app.inference.privacy import (
    DataClassification,
    evaluate_data_egress,
    provider_profile_from_settings,
)


class MemoryCredentials:
    def __init__(self, values: dict[str, str] | None = None) -> None:
        self.values = values or {}
        self.read_names: list[str] = []

    def get(self, name: str) -> str | None:
        self.read_names.append(name)
        return self.values.get(name)


class FakeAdapter:
    def __init__(self, reply: str | None = None) -> None:
        self.reply = reply or f"Synthetic adapter answer. {PROBE_MARKER}"
        self.closed = False
        self.calls = 0

    async def generate_synthetic_probe(self) -> str:
        self.calls += 1
        return self.reply

    async def close(self) -> None:
        self.closed = True


def _settings(**overrides: object) -> Settings:
    values: dict[str, object] = {
        "_env_file": None,
        "inference_provider": "google_gemini",
        "gemini_model": PROBE_MODEL_ID,
        "outbound_provider_name": "google_gemini",
        "outbound_provider_tier": "free",
        "outbound_provider_boundary": "external",
        "outbound_application_use_case": "professional",
        "outbound_application_use_case_confirmed": True,
    }
    values.update(overrides)
    return Settings(**values)


@pytest.mark.asyncio
async def test_probe_exercises_adapter_and_closes_it() -> None:
    credentials = MemoryCredentials(
        {"inference-api-key:google_gemini": "synthetic-test-key-that-is-long-enough"}
    )
    adapter = FakeAdapter()
    factory_calls: list[tuple[str, Settings]] = []

    def factory(api_key: str, settings: Settings) -> FakeAdapter:
        factory_calls.append((api_key, settings))
        return adapter

    settings = _settings()
    before = settings.model_dump()
    reply = await run_synthetic_probe(
        settings=settings,
        credential_store=credentials,
        adapter_factory=factory,
    )

    assert PROBE_MARKER in reply
    assert factory_calls == [("synthetic-test-key-that-is-long-enough", settings)]
    assert adapter.calls == 1
    assert credentials.read_names == ["inference-api-key:google_gemini"]
    assert adapter.closed
    assert settings.model_dump() == before


@pytest.mark.asyncio
async def test_probe_rejects_missing_marker_and_still_closes_adapter() -> None:
    adapter = FakeAdapter("A response without the required marker.")
    with pytest.raises(GeminiProbeError, match="expected synthetic test marker"):
        await run_synthetic_probe(
            settings=_settings(),
            credential_store=MemoryCredentials(
                {"inference-api-key:google_gemini": "synthetic-test-key-that-is-long-enough"}
            ),
            adapter_factory=lambda _key, _settings: adapter,
        )
    assert adapter.closed


def test_probe_rejects_non_gemini_provider_before_reading_key() -> None:
    credentials = MemoryCredentials()
    settings = _settings(inference_provider="mock")

    with pytest.raises(GeminiProbeError, match="INFERENCE_PROVIDER=google_gemini"):
        import asyncio

        asyncio.run(run_synthetic_probe(settings=settings, credential_store=credentials))

    assert credentials.read_names == []


def test_probe_rejects_unexpected_model_before_reading_key() -> None:
    credentials = MemoryCredentials()
    settings = _settings(gemini_model="another-model")

    with pytest.raises(GeminiProbeError, match=PROBE_MODEL_ID):
        import asyncio

        asyncio.run(run_synthetic_probe(settings=settings, credential_store=credentials))

    assert credentials.read_names == []


@pytest.mark.asyncio
async def test_probe_requires_configured_key() -> None:
    credentials = MemoryCredentials()
    with pytest.raises(GeminiProbeError, match="API key is not configured"):
        await run_synthetic_probe(settings=_settings(), credential_store=credentials)


def test_probe_does_not_open_regular_privacy_gate() -> None:
    settings = _settings()
    decision = evaluate_data_egress(
        profile=provider_profile_from_settings(settings),
        actual_provider_id="google_gemini",
        actual_provider_boundary="external",
        classification=DataClassification.PUBLIC,
        today=date.today(),
    )
    assert decision.allowed is False
    assert "terms have not been reviewed" in decision.reason


def test_safe_error_diagnostics_report_only_http_code() -> None:
    class SyntheticServerError(Exception):
        code = 503
        message = "DO NOT PRINT REQUEST OR SECRET CONTENT"

    error = SyntheticServerError()
    assert _safe_http_status(error) == 503
    assert _safe_failure_hint(503).startswith("Google returned a server-side error")
    assert "DO NOT PRINT" not in _safe_failure_hint(503)


def test_safe_error_diagnostics_distinguish_quota_and_authentication() -> None:
    assert "rate-limit/quota" in _safe_failure_hint(429)
    assert "authentication or project permission" in _safe_failure_hint(403)


def test_safe_error_diagnostics_reject_invalid_status_codes() -> None:
    class InvalidCodeError(Exception):
        code = 9999

    assert _safe_http_status(InvalidCodeError()) is None
    assert "No HTTP status code" in _safe_failure_hint(None)


def test_probe_reads_only_sanitized_adapter_status_code() -> None:
    from app.inference.gemini import GeminiProviderError

    error = GeminiProviderError(
        category="service_unavailable",
        status_code=503,
        retry_later=True,
        user_message="Google Gemini is temporarily unavailable (HTTP 503).",
    )
    assert _safe_http_status(error) == 503
    assert "server-side error" in _safe_failure_hint(_safe_http_status(error))
