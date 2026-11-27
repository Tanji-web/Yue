from __future__ import annotations

import asyncio

import pytest

from app.config import Settings
from app.inference.mock import MockInferenceProvider
from app.inference.openrouter import OpenRouterAdapter
from app.inference.privacy import DataClassification
from app.inference.registry import (
    DEFAULT_PROVIDER_REGISTRY,
    create_provider,
    load_provider_api_key,
    provider_credential_name,
    save_provider_api_key,
)
from tests.helpers import MemorySecretStore


def test_mock_is_the_zero_cost_default_provider() -> None:
    settings = Settings(_env_file=None)
    assert settings.inference_provider == "mock"
    provider = create_provider(settings)
    assert isinstance(provider, MockInferenceProvider)
    assert provider.provider_id == "mock"
    assert provider.data_boundary == "local"
    assert not provider.supports_images


def test_mock_provider_never_echoes_or_transmits_the_supplied_content() -> None:
    provider = MockInferenceProvider()
    result = asyncio.run(
        provider.generate(
            system_instruction="Synthetic test persona",
            transcript="SYNTHETIC_SECRET_DO_NOT_ECHO_123456789",
            max_output_tokens=100,
            data_classification=DataClassification.SENSITIVE,
        )
    )
    assert "local mock test successful" in result.casefold()
    assert "no language model was called" in result.casefold()
    assert "no data was sent" in result.casefold()
    assert "SYNTHETIC_SECRET" not in result
    asyncio.run(provider.close())


def test_registry_only_advertises_explicitly_registered_providers() -> None:
    providers = {item.provider_id: item for item in DEFAULT_PROVIDER_REGISTRY.descriptors()}
    assert set(providers) == {"mock", "google_gemini", "openrouter"}
    assert providers["mock"].data_boundary == "local"
    assert providers["google_gemini"].data_boundary == "external"
    assert providers["google_gemini"].requires_api_key
    assert providers["openrouter"].data_boundary == "external"
    assert providers["openrouter"].requires_api_key
    assert not providers["openrouter"].supports_images


def test_unknown_provider_is_rejected() -> None:
    settings = Settings(_env_file=None, inference_provider="not-installed-provider")
    with pytest.raises(ValueError, match="Unsupported inference provider"):
        create_provider(settings)


def test_provider_credential_keys_are_namespaced_and_validated() -> None:
    assert provider_credential_name("google_gemini") == "inference-api-key:google_gemini"
    assert provider_credential_name("openrouter") == "inference-api-key:openrouter"
    with pytest.raises(ValueError, match="simple lowercase identifier"):
        provider_credential_name("../gemini")


def test_provider_key_is_saved_under_generic_and_legacy_gemini_names() -> None:
    store = MemorySecretStore()
    api_key = "synthetic-api-key-value-long-enough-123"
    save_provider_api_key("google_gemini", api_key, credential_store=store)
    assert store.get("inference-api-key:google_gemini") == api_key
    assert store.get("gemini-api-key") == api_key


def test_openrouter_key_is_namespaced_without_gemini_alias() -> None:
    store = MemorySecretStore()
    api_key = "synthetic-openrouter-key-long-enough-123"
    save_provider_api_key("openrouter", api_key, credential_store=store)
    assert store.get("inference-api-key:openrouter") == api_key
    assert store.get("gemini-api-key") is None


def test_legacy_gemini_key_can_be_loaded_without_reconfiguration() -> None:
    store = MemorySecretStore()
    store.set("gemini-api-key", "legacy-synthetic-key-value-long-enough")
    value = load_provider_api_key(
        "google_gemini",
        Settings(_env_file=None),
        credential_store=store,
    )
    assert value == "legacy-synthetic-key-value-long-enough"


def test_mock_provider_does_not_require_or_read_credentials() -> None:
    class ExplodingStore:
        def get(self, name: str) -> str | None:
            raise AssertionError("Mock mode must not access credentials")

        def set(self, name: str, value: str) -> None:
            raise AssertionError("Mock mode must not write credentials")

    provider = create_provider(Settings(_env_file=None), credential_store=ExplodingStore())
    assert isinstance(provider, MockInferenceProvider)


def test_settings_accepts_syntactic_id_but_registry_rejects_unregistered_provider() -> None:
    settings = Settings(_env_file=None, inference_provider="fireworks")
    with pytest.raises(ValueError, match="Unsupported inference provider"):
        create_provider(settings)


def test_mock_profile_is_local_and_does_not_need_external_policy_review() -> None:
    from app.inference.privacy import (
        DataClassification,
        evaluate_data_egress,
        provider_profile_from_settings,
    )

    settings = Settings(_env_file=None)
    profile = provider_profile_from_settings(settings)
    result = evaluate_data_egress(
        profile=profile,
        actual_provider_id="mock",
        actual_provider_boundary="local",
        classification=DataClassification.PERSONAL,
    )
    assert result.allowed
    assert "no provider egress" in result.reason


def test_openrouter_provider_can_be_created_from_namespaced_key() -> None:
    store = MemorySecretStore()
    store.set("inference-api-key:openrouter", "synthetic-openrouter-key-long-enough-123")
    settings = Settings(_env_file=None, inference_provider="openrouter")
    provider = create_provider(settings, credential_store=store)
    assert isinstance(provider, OpenRouterAdapter)
    assert provider.provider_id == "openrouter"
    assert provider.data_boundary == "external"
    assert not provider.supports_images
